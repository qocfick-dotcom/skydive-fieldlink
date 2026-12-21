'use strict';
// Both peers derive fresh, directional AES-GCM keys for every WebSocket.
class RelayLink {
  constructor(socket,secret,resume){
    this.socket=socket;this.secret=secret;this.resume=resume;
    this.put=Promise.resolve();this.take=Promise.resolve();
    this.encoder=new TextEncoder();this.decoder=new TextDecoder();
    this.context=this.encoder.encode('Freefall-FieldCall/1');
    this.tx=this.rx=0;
    socket.binaryType='arraybuffer';
  }
  opts(n){
    const iv=new Uint8Array(12);
    new DataView(iv.buffer).setBigUint64(4,BigInt(n));
    return {name:'AES-GCM',additionalData:this.context,iv};
  }
  async challenge(d){
    if(d.type!=='challenge'||!this.secret||this.up)throw Error('pair');
    const salt=Uint8Array.from(atob(d.salt),c=>c.charCodeAt(0));
    const k=await crypto.subtle.importKey('raw',this.encoder.encode(this.secret),'HKDF',false,['deriveBits']);
    const raw=await crypto.subtle.deriveBits({name:'HKDF',hash:'SHA-256',salt,info:this.context},k,512);
    this.up=await crypto.subtle.importKey('raw',raw.slice(0,32),'AES-GCM',false,['encrypt']);
    this.down=await crypto.subtle.importKey('raw',raw.slice(32),'AES-GCM',false,['decrypt']);
    const proof=await crypto.subtle.encrypt(this.opts(++this.tx),this.up,this.encoder.encode('field-call'));
    this.socket.send(new Blob([new Uint8Array([this.resume?1:0]),proof]));
    this.secret='';
  }
  send(data){
    this.put=this.put.then(async()=>{
      const bytes=data instanceof Blob?await data.arrayBuffer():this.encoder.encode(JSON.stringify(data));
      const sealed=await crypto.subtle.encrypt(this.opts(++this.tx),this.up,bytes);
      if(this.socket.readyState===1)this.socket.send(sealed);
    }).catch(()=>this.socket.close());
    return this.put;
  }
  receive(e,handler){
    this.take=this.take.then(async()=>{
      if(typeof e.data==='string'){
        const d=JSON.parse(e.data);
        if(d.type==='denied')return handler(d);
        return this.challenge(d);
      }
      const bytes=await crypto.subtle.decrypt(this.opts(++this.rx),this.down,e.data);
      await handler(JSON.parse(this.decoder.decode(bytes)));
    }).catch(()=>this.socket.close());
  }
}