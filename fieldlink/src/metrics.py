"""Small, content-free task summaries shared by QQ and the local MCP."""
from pathlib import Path
import json,re
from common import ms
import qq_timing

LABELS={'receipt':'收到回执','media':'资料处理','starting':'连接对话','working':'Codex 执行',
        'capturing':'画面采集','image':'图片投递','text':'文字投递','simulation':'专项演练','selecting':'回执后等待工具调用','ipc':'本机接收'}
LATENCY={'延迟','最近耗时','上次耗时','响应速度','上次回执','最近回执','测速'}
STATUS={'状态','进度','当前状态','调试状态','后台状态','当前位置','当前对话','权限状态','当前项目','当前项目是什么'}

def editor_evidence(record):
    """A visible line alone does not establish which edge was requested."""
    result={}
    if record.get('kind')!='offline_block':return result
    for item in reversed(record.get('navigation',[])):
        if item.get('verified') is not True:continue
        b=item.get('block')
        if isinstance(b,str) and re.fullmatch(r'[\w .&()\-]{1,120} \[(?:FB|FC|OB|DB)\d{1,6}\]',b):
            result['block']=b
            if item.get('verified_by')=='active_scl_line_visible':
                line=record.get('position_line')
                if type(line) is int and line>0:
                    result['line']=line
                    result['position']='unknown'
                    if record.get('position_verified') in ('start','end') and record.get('verified_block')==b:
                        result['position']=record['position_verified']
            break
    b=record.get('verified_block')
    if 'block' not in result and isinstance(b,str) and re.fullmatch(r'[\w .&()\-]{1,120} \[(?:FB|FC|OB|DB)\d{1,6}\]',b):
        result['block']=b
    return result

def compact(record):
    public={k:record[k] for k in ('id','project','received','state','kind','elapsed_ms','execution',
        'failed_stage','capture_stage','page','captured','image_delivery','delivery','monitor_verified')
        if k in record and isinstance(record[k],(str,int,bool))}
    if record.get('source')=='qq':public['has_qq_text']=(record.get('qq_original') or {}).get('format')=='dpapi-user-v1'
    if record.get('kind') in ('qq_status','qq_latency') and type(record.get('qq_sent_ms')) is int:
        public['qq_sent_ms']=record['qq_sent_ms']
        public['sent_to_receive_ms']=record['received']-record['qq_sent_ms']
        public['authorized_at_receipt']=record.get('authorized_at_receipt') is True
    if record.get('qq_http'):
        public['qq_http']=qq_timing.compact(record['qq_http'])
    for start,end,key in [('opened_ms','verified_ms','editor_check_ms'),('verified_ms','result_ms','to_reply_ms'),
                            ('result_ms','result_ack_ms','qq_reply_ms'),('opened_ms','result_ack_ms','after_open_ms')]:
        if type(record.get(start)) is int and type(record.get(end)) is int and record[start]<=record[end]:
            public[key]=record[end]-record[start]
    public['timing_ms']={k:v for k,v in record.get('timing_ms',{}).items() if k in LABELS and type(v) is int}
    prompts=[p for p in record.get('approvals',[]) if p.get('via') in ('qq','local')]
    public['confirmations']=len(prompts)
    waited=approval_span(prompts)
    if prompts and waited is not None:public['approval_wait_ms']=waited
    if type(record.get('result_ack_ms')) is int and waited is not None:
        net=net_ms(record,record['result_ack_ms'])
        if net is not None:public['excluding_approval_ms']=net
    for k in ('catalog_ms','knowledge_reused'):
        if type(record.get(k)) is int:public[k]=record[k]
    if record.get('proposal') in ('inline','baseline'):public['proposal']=record['proposal']
    if record.get('transaction_ms'):
        public['transaction_ms']={k:t for k,t in record['transaction_ms'].items()
            if k in ('preflight','compare_plan','backup','push','access','dispose','compile','verify','save') and type(t) is int and t>=0}
    if record.get('push_times'):
        public['push_times']=[{k:v for k,v in row.items()
            if k in ('preflight_ms','synchronize_ms','readback_ms') and type(v) is int and v>=0} for row in record['push_times']]
    if record.get('vci_lookup'):
        public['vci_lookup']={key:dict(mode=row['mode'],ms=row['ms']) for key,row in record['vci_lookup'].items()
            if key in ('baseline','preview','plan','push','compare') and row.get('mode') in ('enumerated','indexed_find')
            and type(row.get('ms')) is int}
    if record.get('coverage') in ('diagnose','exact'):public['coverage']=record['coverage']
    for key in ('scope_bytes','bom_count','write_count','pages_sent','source_pages','dependency_reads','dependency_count','source_continuations','staged_edits','source_batches'):
        if type(record.get(key)) is int:public[key]=record[key]
    if record.get('timing_requested') and record.get('execution') in ('stopped','unverified'):
        net=net_ms(record,record.get('result_ms'))
        if net is not None:public['stopped_net_ms']=net
    if record.get('task_clock') and record.get('kind')!='scl_sync':
        net=net_ms(record,record.get('result_ms'))
        if net is not None:public['task_net_ms']=net
    if record.get('object_ids'):
        public['object_ids']=[s for s in record['object_ids'] if re.fullmatch('[a-f0-9]{12}',s)]
    if record.get('resolution') in ('catalog','review','reviewed','ambiguous'):
        public['resolution']=record['resolution']
        if type(record.get('candidate_count')) is int:public['candidate_count']=record['candidate_count']
    if record.get('kind')=='scl_sync':
        if record.get('mobile_result') in ('local','tia'):public['mobile_result']=record['mobile_result']
        if record.get('mobile_result')=='tia' and record.get('sync_verified') is True:
            net=net_ms(record,record.get('result_ms'))
            if net is not None:public['task_net_ms']=net
        if record.get('background') in ('verified','stopped'):public['background']=record['background']
        if record.get('exception_delivery') in ('acknowledged','unknown'):public['exception_delivery']=record['exception_delivery']
        if record.get('proposed_authority') in ('ask','direct'):public['proposed_authority']=record['proposed_authority']
        for name,end in [('local_net_ms',(record.get('milestones') or {}).get('validated')),
                         ('local_ack_net_ms',record.get('local_ack_ms')),('verified_net_ms',record.get('verified_ms'))]:
            net=net_ms(record,end)
            if net is not None:public[name]=net
        if 'verified_net_ms' in public and 'local_net_ms' in public:
            span=max(0,public['verified_net_ms']-public['local_net_ms'])
            public['writeback_net_ms']=span
            if record.get('mobile_result')=='local':public['background_net_ms']=span
    # Match each approval to its actual time interval, not just the tool name.
    # A preview and its write frequently share the same name.
    rows=[]
    for t in record.get('tool_times',[])[:100]:
        name=t.get('tool','')
        start=t.get('at')
        span=t.get('elapsed_ms')
        if not (type(start) is int and type(span) is int and span>=0 and re.fullmatch(r'[\w./-]{1,100}',name)):continue
        wait=approval_span([a for a in prompts if a.get('tool')==name],start,start+span)
        if wait is None:continue
        rows.append(dict(tool=name,elapsed_ms=span,approval_ms=min(span,wait),excluding_approval_ms=max(0,span-wait)))
    if rows:public['tool_breakdown']=rows
    if record.get('connection') in ('existing','open','attach'):public['connection']=record['connection']
    timings=tool_times(record)
    if timings:public['longest_tool']=max(timings,key=lambda t:t['elapsed_ms'])
    plc=[t for t in timings if t['tool'].startswith('superplc_')]
    if plc:
        public.update(legacy_block_calls=sum(t['tool']=='superplc_read_block' for t in plc),
                      index_calls=sum(t['tool']=='superplc_resolve' for t in plc)+int('plc_matches' in record),
                      v3_batch_calls=sum(t['tool']=='superplc_batch' for t in plc)+len(record.get('plc_events',())),
                      async_submissions=sum(t['tool']=='superplc_submit' for t in plc),
                      superplc_calls=len(plc),superplc_ms=sum(t['elapsed_ms'] for t in plc),
                      status_calls=sum(t['tool']=='superplc_status' for t in plc),
                      batch_calls=sum(t['tool'] in ('superplc_read_block','superplc_batch') for t in plc)+
                                  len(record.get('plc_events',())))
    if record.get('plc_events'):
        public['plc_events']=[v for v in record['plc_events'][:2] if isinstance(v,str) and re.fullmatch('evt_[0-9a-f]{32}',v)]
    for key,pattern in [('plc_event',r'evt_[0-9a-f]{32}'),('plc_version',r'3\.\d+\.\d+'),
                        ('plc_state','pending|queued|running|succeeded|failed|cancelled|unknown')]:
        val=record.get(key)
        if isinstance(val,str) and re.fullmatch(pattern,val):public[key]=val
    for k in ('plc_generation','plc_steps','plc_matches','plc_submit_ms','plc_polls','plc_queue_ms',
              'plc_execution_ms','plc_job_ms','decision_ms'):
        if type(record.get(k)) is int and record[k]>=0:public[k]=record[k]
    if record.get('kind')=='block_analysis' and type(record.get('block_count')) is int:
        public['block_count']=record['block_count']
    if record.get('dispatch_path')=='codex' and 'working' in public['timing_ms']:
        periods=record.get('tool_times') or []
        if len(periods)==len(record.get('tools') or []) and all(
                type(t.get('at')) is int and type(t.get('elapsed_ms')) is int and t['elapsed_ms']>=0 for t in periods):
            covered=end=0
            for t in sorted(periods,key=lambda t:t['at']):
                start=t['at'];stop=start+t['elapsed_ms']
                covered+=max(0,stop-max(start,end))
                end=max(end,stop)
            if covered<=public['timing_ms']['working']:
                public.update(tool_wall_ms=covered,other_work_ms=public['timing_ms']['working']-covered)
    public['tools']=len(record.get('tools') or ())
    if record.get('number_checks'):
        public['number_checks']=[dict(name=i['name'],exported=i['exported'],actual=i['actual'])
            for i in record['number_checks'] if re.fullmatch(r'[\w .\-]{1,96}',i.get('name',''))
            and all(re.fullmatch(r'(?:FC|FB|DB|OB)\d{1,6}',i.get(k,'')) for k in ('exported','actual'))]
    if record.get('dispatch_path') in ('skydive','codex','special','hmi','field','knowledge','engineering'):public['dispatch_path']=record['dispatch_path']
    if record.get('field_calls'):
        public['field_calls']=[{k:v for k,v in c.items() if k=='tool' or (k in ('elapsed_ms','offset_ms','responded_ms') and type(v) is int)} for c in record['field_calls'] if re.fullmatch('fieldlink_[a-z_]{1,40}',str(c.get('tool','')))]
    for k in ('skipped_ancestors','branch_wall_ms','branch_focus_ms','open_wall_ms','open_focus_ms',
              'viewport_wall_ms','viewport_focus_ms','agent_input_chars','turn_started_ms','first_call_ms','catalog_version','preflight_count','last_preflight_ms','result_ms','result_ack_ms','timing_ack_ms','opened_ms','read_waits','position_ms','read_complete_ms','ancestor_reuse'):
        if type(record.get(k)) is int:public[k]=record[k]
    if record.get('local_delivery') in ('unknown','acknowledged'):public['local_delivery']=record['local_delivery']
    for k in ('scope_reviews','scope_count','edit_count','first_args_chars','wire_edit_groups','turn_sent_ms','previous_generation','refreshed_generation','version_check_ms','model_timeout_ms','model_wait_ms','local_result_ms','local_ack_ms'):
        if type(record.get(k)) is int:public[k]=record[k]
    compiler=record.get('compiler_ms')
    if isinstance(compiler,dict) and compiler:
        public['compiler_ms']={k:t for k,t in compiler.items()
            if k in ('resolve','native','diagnostics','save') and type(t) is int and t>=0}
    for k in ('stop_code','delivery_error','consent_basis'):
        if re.fullmatch(r'[\w.]{1,64}',str(record.get(k,'')),re.ASCII):public[k]=record[k]
    if record.get('transaction_mode') in ('bound_batch','reviewed'):public['transaction_mode']=record['transaction_mode']
    for k in ('mapping_reused','sync_verified','local_restored','baseline_reused'):
        if type(record.get(k)) is bool:public[k]=record[k]
    for k in ('change_event','preview_event'):
        if re.fullmatch(r'evt_[0-9a-f]{32}',str(record.get(k,''))):public[k]=record[k]
    for k in ('scope_id','baseline','change_digest'):
        if re.fullmatch('[a-f0-9]{16}',str(record.get(k,''))):public[k]=record[k]
    if record.get('consent') in ('task_scope','qq','requested','review'):public['consent']=record['consent']
    if record.get('change_status') in ('applied','changed_unverified','rolled_back','applied_compile_failed','applied_save_failed','partial'):
        public['change_status']=record['change_status']
    events=('binding','baseline_ready','patch_ready','validated','preview_ok','applying','returned','verified')
    marks=record.get('milestones') or {}
    if marks:
        public['milestones']={k:marks[k] for k in events if type(marks.get(k)) is int}
        if record.get('change_stage') in events:public['change_stage']=record['change_stage']
    costs={}
    for a,b,k in [('turn_started_ms','first_call_ms','first_model'),('turn_sent_ms','turn_started_ms','start_rpc')]:
        if type(record.get(a)) is int and type(record.get(b)) is int and record[b]>=record[a]:costs[k]=record[b]-record[a]
    for a,b,k in [('binding','baseline_ready','prepare'),('validated','preview_ok','preview'),
                  ('patch_ready','validated','validate'),('applying','returned','apply'),('returned','verified','verify')]:
        if type(marks.get(a)) is int and type(marks.get(b)) is int and marks[b]>=marks[a]:costs[k]=marks[b]-marks[a]
    turns=public.get('field_calls',[])
    if any(t.get('tool')=='fieldlink_next' for t in turns):
        costs['page_wait']=sum(b['offset_ms']-a['responded_ms'] for a,b in zip(turns,turns[1:])
            if b.get('tool')=='fieldlink_next' and 'responded_ms' in a and b.get('offset_ms',-1)>=a['responded_ms'])
    waits=[b['offset_ms']-a['responded_ms'] for a,b in zip(turns,turns[1:]) if 'responded_ms' in a and b.get('offset_ms',-1)>=a['responded_ms']]
    if waits:costs['followup_model']=sum(waits)
    for a,b in zip(turns,turns[1:]):
        if (a.get('tool')=='fieldlink_prepare' and b.get('tool') in ('fieldlink_patch','fieldlink_next','fieldlink_conclusion')
                and 'responded_ms' in a and 'baseline_ready' in marks):
            costs['baseline_overlap']=max(0,min(marks['baseline_ready'],b['offset_ms'])-a['responded_ms'])
    if costs:public['segments_ms']=costs
    if record.get('timing_requested') is True:public['timing_requested']=True
    if record.get('editor_only') is True:public['editor_only']=True
    for key in ('agent_preloaded','preflight_lean','status_lean','checked_path'):
        if type(record.get(key)) is bool:public[key]=record[key]
    if record.get('timing_delivery') in ('unknown','acknowledged'):public['timing_delivery']=record['timing_delivery']
    if record.get('source') in ('qq','codex'):public['source']=record['source']
    if re.fullmatch('[0-9a-f]{8}',str(record.get('reply_to',''))):public['reply_to']=record['reply_to']
    if re.fullmatch('[0-9a-f]{32}',str(record.get('field_service',''))):public['field_service']=record['field_service']
    if re.fullmatch('fieldlink_[a-z_]{1,40}',str(record.get('field_tool',''))):public['field_tool']=record['field_tool']
    for k in ('decision_ms','agent_ready_ms','agent_reused','context_before','context_revision','lookups','needs_view','needs_image','view_verified'):
        if type(record.get(k)) in (int,bool):public[k]=record[k]
    if type(record.get('block_number_changed')) is bool:public['block_number_changed']=record['block_number_changed']
    if record.get('context_mode') in ('verified_read','prepared','fresh'):public['context_mode']=record['context_mode']
    if type(record.get('identity_reused')) is bool:public['identity_reused']=record['identity_reused']
    for k in ('executor_job','executor_reused','context_reused','context_age_ms','preflight_ms',
              'executor_wait_ms','executor_startup_ms','dispatch_ms','verified_ms','focus_ms'):
        if type(record.get(k)) in (int,bool):public[k]=record[k]
    if re.fullmatch('[0-9a-f]{8}',str(record.get('executor_id',''))):public['executor_id']=record['executor_id']
    if re.fullmatch('[0-9a-f]{12}',str(record.get('desktop_executor',''))):
        public['desktop_executor']=record['desktop_executor']
        for key in ('decision_rounds','condition_misses','desktop_reused','desktop_attempted','desktop_ready_ms','desktop_find_ms','desktop_prepared_ms','desktop_native_ms',
                    'desktop_ms','desktop_done','desktop_count','desktop_job'):
            if type(record.get(key)) in (int,bool):public[key]=record[key]
        if record.get('desktop_status') in ('completed','blocked','unknown','stopped','cancelled','duplicate'):
            public['desktop_status']=record['desktop_status']
        public['desktop_apps']=[app for app in record.get('desktop_apps',[]) if re.fullmatch('[a-z0-9-]{1,32}',app)]
    if type(record.get('view_count')) is int:
        public.update(view_count=record['view_count'],view_done=record.get('view_done',0),
                      view_times_ms=[r['elapsed_ms'] for r in record.get('view_results',[])])
    if record.get('route') in ('freefall','dedicated_mcp'):public['route']=record['route']
    if 'navigation_times' in record:
        public['navigation_times']=[dict(op=v['op'],ms=v['ms']) for v in record['navigation_times'][:12]
            if v.get('op') in ('project','expand','open','tag_table','network','viewport') and type(v.get('ms')) is int]
    return public

def tool_times(record):
    rows=[]
    for t in record.get('tool_times',[])[:120]:
        name=t.get('tool') or ''
        if type(t.get('elapsed_ms')) is int and re.fullmatch(r'[\w./-]{1,100}',name):
            rows.append(dict(tool=name,elapsed_ms=t['elapsed_ms']))
    return rows

def recent(home,limit=3):
    paths=sorted((p for p in Path(home).glob('task-*.json') if re.fullmatch(r'task-\d{10,16}-[0-9a-f]{8}\.json',p.name)), reverse=True)
    result=[]
    for p in paths[:limit]:
        try:
            if p.is_symlink() or p.stat().st_size>2097152:continue
            result.append(compact(json.loads(p.read_text('utf8'))))
        except (OSError,ValueError,TypeError,AttributeError):continue
    return result

def approval_span(prompts,start=None,stop=None):
    """Union of actual waits. Concurrent prompts may occupy the same time."""
    spans=[]
    untimed=0
    for p in prompts:
        duration=p.get('wait_ms')
        if type(duration) is not int or duration<0:return None
        if type(p.get('at')) is int:
            a,b=p['at'],p['at']+duration
            if start is not None:a,b=max(a,start),min(b,stop)
            if b>a:spans.append((a,b))
        elif start is not None:return None
        else:untimed+=duration
    end=0
    for a,b in sorted(spans):
        untimed+=max(0,b-max(a,end))
        end=max(end,b)
    return untimed

def net_ms(record,end):
    """Only subtract manual waits overlapping this endpoint, never later waits."""
    if type(end) is not int or end<0:return None
    prompts=[p for p in record.get('approvals',[]) if p.get('via') in ('qq','local')]
    start=record.get('received')
    if type(start) is int and all(type(p.get('at')) is int for p in prompts):
        wait=approval_span(prompts,start,start+end)
    elif record.get('kind')=='scl_sync' and prompts:return None
    else:wait=approval_span(prompts)
    return max(0,end-wait) if wait is not None else None

def local_line(m):
    net=m.get('local_net_ms')
    if net is None:net=net_ms(m,(m.get('milestones') or {}).get('validated'))
    return '本地净用时 %.2f 秒'%(net/1000) if net is not None else '本地用时未核实'

def seconds_text(milliseconds):
    return '%d.%02d 秒'%divmod((milliseconds+5)//10,100)

def task_line(m):
    net=m.get('task_net_ms')
    if net is None and 'confirmations' not in m:net=net_ms(m,m.get('result_ms'))
    return '任务用时 '+seconds_text(net) if net is not None else '任务用时未核实'

def mobile_timing(m):
    if type(m.get('stopped_net_ms')) is int:
        return '任务 '+m['id']+'\n截至停止 '+seconds_text(m['stopped_net_ms'])+'，未核实完整写回。'
    if m.get('sync_verified') and m.get('mobile_result')=='tia':
        lines=['任务 '+m['id'],task_line(m)]
        if m.get('approval_wait_ms'):lines.append('已扣除确认等待 '+seconds_text(m['approval_wait_ms']))
        if type(m.get('excluding_approval_ms')) is int:
            lines.append('含 QQ 回执 '+seconds_text(m['excluding_approval_ms']))
        elif m.get('delivery')=='unknown':lines.append('博途已完成，QQ 回执未核实，请勿重发。')
        return '\n'.join(lines)
    lines=['任务 '+m['id'],local_line(m)]
    if m.get('state')=='stopped':
        lines.append('本次已撤销' if m.get('local_restored') else '本次已停止，请核实结果。')
    if type(m.get('local_ack_net_ms')) is int:
        lines.append('含 QQ 回执 %.2f 秒'%(m['local_ack_net_ms']/1000))
    return '\n'.join(lines)

class TaskHistory:
    """Only bounded metrics, isolated by active service, project and source."""
    def __init__(self,service,project):
        self.service=service
        self.project=project
        self.rows={'qq':[],'codex':[]}
    def remember(self,m):
        source=m.get('source')
        if (source not in self.rows or m.get('field_service')!=self.service or m.get('project')!=self.project
                or not re.fullmatch(r'[0-9a-f]{8}',str(m.get('id','')))
                or m.get('kind')=='task_trace' or m.get('field_tool')=='fieldlink_trace'
                or m.get('state') not in ('complete','partial','unverified','stopped')
                or m.get('delivery')!=('acknowledged' if source=='qq' else 'local')):return
        entry={k:m[k] for k in ('id','source','state','received','first_call_ms','result_ms','result_ack_ms','qq_reply_ms',
               'confirmations','approval_wait_ms','excluding_approval_ms','other_work_ms','tool_wall_ms',
               'opened_ms','verified_ms','read_complete_ms','dispatch_path','elapsed_ms','kind','editor_check_ms',
               'plc_execution_ms','plc_queue_ms','agent_ready_ms','turn_started_ms','executor_reused','context_reused','segments_ms','consent','sync_verified','local_ack_ms','local_delivery',
               'local_net_ms','local_ack_net_ms','verified_net_ms','writeback_net_ms','task_net_ms','local_restored','mobile_result') if k in m}
        tools=m.get('tool_breakdown',())
        entry['tools']=[[t['tool'],t['excluding_approval_ms'],t['approval_ms']] for t in tools[:32]]
        entry['tool_count']=m.get('tools',len(tools))
        self.rows[source]=[entry,*self.rows[source][:5]]
    def get(self,source,task_id):
        rows=self.rows.get(source,[])
        if task_id=='latest':return rows[0] if rows else None
        hits=[m for m in rows if m['id']==task_id]
        return hits[0] if len(hits)==1 else None
    def summary(self,source):
        return [{k:m[k] for k in ('id','kind','state','dispatch_path') if k in m} for m in self.rows.get(source,[])]

def trace_reply(m):
    if m.get('source')=='qq' and m.get('kind')=='scl_sync' and 'local_net_ms' in m:
        return mobile_timing(m)
    status={'complete':'已完成','partial':'部分完成','unverified':'未核实','stopped':'已停止'}
    lines=['任务 '+m['id']+'  ·  '+status.get(m.get('state'),'已结束')]
    def show(label,k):
        if type(m.get(k)) is int:lines.append(label+'  %.2f 秒'%(m[k]/1000))
    if 'result_ack_ms' in m:show('收件至 QQ 确认主结果','result_ack_ms')
    else:show('本机总用时','elapsed_ms')
    if m.get('confirmations'):
        lines.append('人工确认  %d 次'%m['confirmations'])
        show('确认等待','approval_wait_ms')
        show('扣除确认后','excluding_approval_ms')
    else:lines.append('人工确认  0 次')
    show('首次工具调用前','first_call_ms')
    if m.get('agent_ready_ms',0)>=100:show('  其中等待会话','agent_ready_ms')
    if 0<m.get('turn_started_ms',0)<=m.get('first_call_ms',0):
        lines.append('  其中等待模型调用工具  %.2f 秒'%((m['first_call_ms']-m['turn_started_ms'])/1000))
    if m.get('kind')=='scl_sync':
        show('收件至本地修改回执','local_ack_ms')
        for key,label in [('prepare','核验修改基线'),('followup_model','生成方案'),('validate','文件校验'),('preview','事务预演'),('apply','写回事务')]:
            cost=(m.get('segments_ms') or {}).get(key)
            if cost is not None:lines.append(label+'  %.2f 秒'%(cost/1000))
    show('收件至工程回读完成','read_complete_ms')
    show('工程队列等待','plc_queue_ms')
    show('工程工具执行','plc_execution_ms')
    if m.get('kind')=='block_analysis' and type(m.get('read_complete_ms')) is int:
        end=m.get('result_ms',m.get('elapsed_ms') if 'result_ack_ms' not in m else None)
        if type(end) is int and end>=m['read_complete_ms']:
            lines.append('回读后至生成结果  %.2f 秒'%((end-m['read_complete_ms'])/1000))
    show('打开后核实','editor_check_ms')
    show('开发会话中工具外耗时','other_work_ms')
    show('QQ 主结果投递','qq_reply_ms')
    names={'superplc_resolve':'索引查询','superplc_status':'工程状态','superplc_online_status':'在线状态',
           'superplc_read_block':'读取程序','superplc_inspect':'批读程序','superplc_vci_prepare_edit':'修改前比对',
           'superplc_change_transaction':'变更事务','freefall_tia_navigate':'博途导航',
           'freefall_tia_inspect':'核实界面','superplc_submit':'提交只读任务','superplc_job':'等待原任务',
           'superplc_service_health':'服务检查','freefall_lab_route':'执行路径'}
    if m['tools']:
        lines+=['','工具明细（已扣确认，重叠时段不相加）']
        for name,net,wait in m['tools'][:16]:
            lines.append('%s  %.2f 秒'%(names.get(name,name),net/1000)+('  ·  另等确认 %.2f 秒'%(wait/1000) if wait else ''))
        if m['tool_count']>16:lines.append('共 %d 次，仅列前 16 次。'%m['tool_count'])
    return '\n'.join(lines)

def receipt(record):
    """Cumulative milestones for this message, including the actual result API acknowledgement."""
    if record.get('kind')=='scl_sync' and record.get('mobile_result') in ('local','tia'):
        return mobile_timing(compact(record))
    lines=['收件至 QQ 确认结果  %.2f 秒'%(record['result_ack_ms']/1000)]
    for key,name in [('first_call_ms','首次工具调用'),('read_complete_ms','工程回读完成'),('dispatch_ms','开始导航'),('opened_ms','目标程序激活'),('position_ms','代码定位'),('local_ack_ms','QQ 确认本地修改回执'),('verified_ms','工程写回核实' if record.get('kind')=='scl_sync' else '页面核实')]:
        if type(record.get(key)) is int:lines.append('收件至%s  %.2f 秒'%(name,record[key]/1000))
    if 0<record.get('turn_started_ms',0)<=record.get('first_call_ms',0):
        lines.append('会话准备  %.2f 秒  ·  等待模型调用工具  %.2f 秒'%(
            record.get('agent_ready_ms',0)/1000,(record['first_call_ms']-record['turn_started_ms'])/1000))
    if record.get('kind')=='scl_sync':
        info=compact(record)
        for key,label in [('prepare','工程与基线核对'),('followup_model','生成修改方案'),('validate','修改与文件校验'),('preview','事务预演'),('apply','同步、编译、回比与保存')]:
            cost=info.get('segments_ms',{}).get(key)
            if cost is not None:lines.append(label+'  %.2f 秒'%(cost/1000))
        if info.get('consent')=='task_scope':lines.append('本次任务已授权  ·  无额外确认')
        if info.get('approval_wait_ms'):lines.append('确认等待  %.2f 秒'%(info['approval_wait_ms']/1000))
    if record.get('branch_wall_ms'):
        lines.append('展开工程树  %.2f 秒（含切换前台等等待）'%(record['branch_wall_ms']/1000))
    if record.get('kind')=='block_analysis' and 0<record.get('read_complete_ms',0)<=record.get('result_ms',0):
        lines.append('回读后至生成结果  %.2f 秒'%((record['result_ms']-record['read_complete_ms'])/1000))
    if record.get('dispatch_path')=='codex':
        m=compact(record)
        if m.get('approval_wait_ms') and 'excluding_approval_ms' in m:
            lines.append('确认等待  %.2f 秒  ·  扣除后 %.2f 秒'%(m['approval_wait_ms']/1000,m['excluding_approval_ms']/1000))
        if 'tool_wall_ms' in m:
            lines.append('开发会话工具占用  %.2f 秒（含确认）  ·  其余 %.2f 秒'%(m['tool_wall_ms']/1000,m['other_work_ms']/1000))
    if 'plc_job_ms' in record:
        lines.append('SuperPLC  %.2f 秒  ·  含排队 %d 毫秒'%(record['plc_job_ms']/1000,record['plc_queue_ms']))
    if 'verified_ms' in record and 'opened_ms' in record:
        lines.append('打开后核实  %.2f 秒'%((record['verified_ms']-record['opened_ms'])/1000))
    lines.append('结果发送  %.2f 秒'%((record['result_ack_ms']-record['result_ms'])/1000))
    return '\n'.join(lines)

def timing(last,recv):
    if last and last.get('kind')=='scl_sync' and 'local_net_ms' in last:return mobile_timing(last)
    lines=['R10  ·  本机处理 '+str(max(0,ms()-recv))+' 毫秒（发出回复前）']
    if not last:return lines[0]+'\n本班还没有已结束的任务。'
    lines.append('上次 '+last['id']+'  ·  共 '+format(last['elapsed_ms']/1000,'.2f')+' 秒')
    if last.get('timing_requested') and 'result_ack_ms' in last:
        lines.append('其中收件至 QQ 确认主结果  %.2f 秒'%(last['result_ack_ms']/1000))
    times=last.get('timing_ms',{})
    labels=dict(LABELS)
    if last.get('dispatch_path')=='codex':lines.append('Codex  ·  通用对话')
    if last.get('superplc_calls'):
        lines.append('SuperPLC  ·  %d 次，合计 %.2f 秒，完整状态 %d 次'%(last['superplc_calls'],last['superplc_ms']/1000,last['status_calls']))
    if 'decision_ms' in last:lines.append('首次工具调用  '+format(last.get('first_call_ms',last['decision_ms'])/1000,'.2f')+' 秒（含回执重叠）')
    if last.get('lookups'):lines.append('现场取证 %d 次，最终派发 %.2f 秒'%(last['lookups'],last['decision_ms']/1000))
    if last.get('kind') in ('offline_observe','offline_project','offline_table','offline_block','offline_network'):
        labels.update(working='核验与操作',starting='等待执行器')
        mode={'verified_read':'复用工程，仅回读','prepared':'复用工程预检','fresh':'重新核对工程'}.get(last.get('context_mode'))
        lines.append('Skydive  ·  '+('复用执行器' if last.get('executor_reused') else '启动执行器')+
                     ('  ·  '+mode if mode else ''))
        if 'verified_ms' in last:lines.append('收件至页面核实  '+format(last['verified_ms']/1000,'.2f')+' 秒')
    lines.extend(labels[k]+'  '+format(v/1000,'.2f')+' 秒' for k,v in times.items() if k in labels)
    if 'tool_wall_ms' in last:
        lines.append('执行中工具占用 %.2f 秒，其他耗时 %.2f 秒'%(last['tool_wall_ms']/1000,last['other_work_ms']/1000))
    if 'approval_wait_ms' in last:lines.append('其中等待确认  '+format(last['approval_wait_ms']/1000,'.2f')+' 秒')
    if 'after_open_ms' in last:
        lines.append('打开至 QQ 确认  %.2f 秒  ·  其中投递 %.2f 秒'%(last['after_open_ms']/1000,last.get('qq_reply_ms',0)/1000))
    if 'plc_job_ms' in last:
        lines.append('SuperPLC  ·  %d 步  ·  排队 %d 毫秒  ·  执行 %d 毫秒'%(
            last['plc_steps'],last['plc_queue_ms'],last['plc_execution_ms']))
    slow=last.get('longest_tool')
    if slow:lines.append('最慢调用  '+slow['tool']+'  '+format(slow['elapsed_ms']/1000,'.2f')+' 秒')
    status={'complete':'已完成','partial':'部分完成','unverified':'未核实','stopped':'已停止','clarify':'待补充目标','cancelled':'已取消'}
    lines.append(status.get(last['state'],'未完成')+'  ·  工具确认 '+str(last['confirmations'])+' 次')
    return '\n'.join(lines)
