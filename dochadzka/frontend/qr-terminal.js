/* QR module for the existing authenticated BID kiosk (RFID/NFC stays optional). */
(()=>{
"use strict";
const $=s=>document.querySelector(s);
const field=$("#qrScanInput"),btn=$("#qrScanSubmit"),cameraBtn=$("#qrCameraStart"),
 stopBtn=$("#qrCameraStop"),vid=$("#qrVideo"),info=$("#qrTerminalFeedback");
if(!field||!btn)return;
let stream=null,detector=null,loop=null,busy=false,lastPayload="",lastAt=0;
function say(value,ok=false){info.textContent=value;info.className="qr-terminal-message "+(ok?"success":"failure")}
async function scan(payload){
 const p=String(payload||"").trim();
 if(busy||!p)return;
 if(!p.startsWith("BIDQR1:")){say("Kód nie je dochádzkový QR BID.");return}
 if(!cfg.id||!cfg.key){say("Najprv nastav ID a kľúč terminálu.");return}
 if(p===lastPayload&&Date.now()-lastAt<1500)return;
 busy=true;lastPayload=p;lastAt=Date.now();
 try{
   const response=await fetch("/api/qr/terminal/scan",{
     method:"POST",headers:headers(),body:JSON.stringify({scan_payload:p}),cache:"no-store"});
   const data=await response.json().catch(()=>({detail:"Neznáma odpoveď"}));
   if(!response.ok)throw Error(typeof data.detail==="string"?data.detail:"QR skenovanie nebolo prijaté");
   say("✓ "+data.employee+" · "+data.label+" · "+new Date(data.server_time).toLocaleTimeString("sk-SK")+" · zapísané",true);
   if(typeof beep==="function")beep(true);
 }catch(error){say("✕ "+error.message);if(typeof beep==="function")beep(false)}
 finally{busy=false;field.value="";field.focus()}
}
btn.onclick=()=>scan(field.value);
field.addEventListener("keydown",ev=>{if(ev.key==="Enter"){ev.preventDefault();void scan(field.value)}});
async function stop(){
 if(loop){clearInterval(loop);loop=null}
 if(stream){for(const track of stream.getTracks())track.stop();stream=null}
 vid.pause();vid.srcObject=null;vid.hidden=true;stopBtn.hidden=true;cameraBtn.disabled=false;
}
cameraBtn.onclick=async()=>{
 if(!window.isSecureContext||!navigator.mediaDevices?.getUserMedia){
   say("Kamera vyžaduje HTTPS a súhlas s použitím kamery. Alternatíva: USB QR čítačka.");return;
 }
 if(!("BarcodeDetector" in window)){
   say("Tento prehliadač nemá rozpoznávanie QR. Použi Chrome s podporou BarcodeDetector alebo USB 2D QR čítačku.");return;
 }
 if(!cfg.id||!cfg.key){say("Najprv nastav terminál a jeho kľúč.");return}
 try{
   detector=new BarcodeDetector({formats:["qr_code"]});
   stream=await navigator.mediaDevices.getUserMedia({video:{facingMode:"environment"}});
   vid.srcObject=stream;vid.hidden=false;await vid.play();
   cameraBtn.disabled=true;stopBtn.hidden=false;say("Kamera beží. Ukáž QR kód.");
   loop=setInterval(async()=>{
     if(busy||vid.readyState<2)return;
     try{const codes=await detector.detect(vid);
         if(codes.length)await scan(codes[0].rawValue)}
     catch{}},380);
 }catch(error){say("Kamera sa nepodarila spustiť: "+error.message);await stop();}
};
stopBtn.onclick=stop;
document.addEventListener("visibilitychange",()=>{if(document.hidden)void stop()});
// QR is the primary inexpensive terminal input; legacy RFID remains optional.
field.focus();
})();
