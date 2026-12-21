'use strict';
// A single stream per conversation. Keep the first consonant in a 300 ms ring.
// The PC retains final voice detection and transcription.
class MobileVoice {
  constructor(deliver){
    this.deliver=deliver;this.now=0;this.ended=false;
    this.floor=65;this.reset();
    this.init();
  }
  reset(){
    this.pre=[];this.preSamples=0;this.tail=0;this.onset=0;
    this.parts=[];this.narrow=[];this.cutoff=this.now;this.low=0;
    if(this.opus?.state==='configured')this.opus.reset();
    if(this.opus?.state==='unconfigured')this.opus.configure(this.config);
  }
  async init(){
    try{
      const config={codec:'opus',sampleRate:16000,numberOfChannels:1,bitrate:14000};
      if(!window.AudioEncoder||!(await AudioEncoder.isConfigSupported(config)).supported||this.ended)return;
      this.config=config;
      this.opus=new AudioEncoder({
        output:chunk=>{
          if(this.ended||chunk.timestamp<this.cutoff)return;
          const b=new Uint8Array(2+chunk.byteLength);
          new DataView(b.buffer).setUint16(0,chunk.byteLength);chunk.copyTo(b.subarray(2));
          this.parts.push(b);if(this.parts.length>=10)this.flush();
        },
        error:()=>{this.opus=null;this.parts=[]}
      });
      this.opus.configure(config);
    }catch{this.opus=null}
  }
  flush(){
    if(this.parts.length&&!this.ended)this.deliver(new Blob(['O',...this.parts]));
    this.parts=[];
  }
  encode(pcm){
    if(this.opus?.state==='configured'){
      try{
        const input=new AudioData({format:'s16',sampleRate:16000,numberOfFrames:pcm.length,
          numberOfChannels:1,timestamp:this.now,data:pcm});
        this.now+=Math.round(1e6*pcm.length/16000);
        this.opus.encode(input);input.close();return;
      }catch{this.opus.close();this.opus=null}
    }
    // Narrow-band voice fallback for browsers without WebCodecs.
    const bytes=new Uint8Array(Math.floor(pcm.length/2));
    for(let i=0;i<bytes.length;i++){
      const x=(pcm[i*2]+pcm[i*2+1])/65536;
      bytes[i]=128+Math.round(Math.sign(x)*127*Math.log1p(255*Math.abs(x))/Math.log(256));
    }
    this.narrow??=[];this.narrow.push(bytes);
    if(this.narrow.length>=5){this.deliver(new Blob(['U',...this.narrow]));this.narrow=[]}
  }
  feed(pcm){
    if(this.ended||!pcm.length)return;
    // Use the filtered signal for detection only. The original PCM goes to the encoder.
    let total=0,band=0;
    for(const x of pcm){
      this.low+=.09*(x-this.low);
      const y=x-this.low;band+=y*y;total+=x*x;
    }
    const rms=Math.sqrt(band/pcm.length);
    const voiced=band>total*.28&&rms>Math.max(this.tail?130:190,this.floor*(this.tail?1.6:2.8));
    if(!this.tail){
      this.pre.push(pcm);this.preSamples+=pcm.length;
      while(this.preSamples-this.pre[0].length>=4800)this.preSamples-=this.pre.shift().length;
      this.onset=voiced?this.onset+pcm.length:0;
      if(!voiced)this.floor=.96*this.floor+.04*Math.min(rms,1200);
      if(this.onset<960)return; // 60 ms avoids starting on an isolated impact
      for(const b of this.pre)this.encode(b);
      this.pre=[];this.preSamples=0;this.onset=0;
    }else this.encode(pcm);
    // Include enough silence for the PC to finalize the utterance.
    this.tail=voiced?12800:Math.max(0,this.tail-pcm.length);
    if(!this.tail){
      if(this.opus?.state==='configured')this.opus.flush().then(()=>this.flush()).catch(()=>{});
      this.flush();
      if(this.narrow?.length){this.deliver(new Blob(['U',...this.narrow]));this.narrow=[]}
    }
  }
  close(){
    this.ended=true;
    if(this.opus&&this.opus.state!=='closed')this.opus.close();
  }
}