function connectDesktopNavigation(){
  let socket,retry;
  const connect=()=>{
    socket=new WebSocket((location.protocol==="https:"?"wss:":"ws:")+"//"+location.host+"/api/desktop/navigation");
    socket.onmessage=event=>{
      let message;try{message=JSON.parse(event.data);}catch(_){return;}
      if(message.type==="ready"){document.body.dataset.desktopConnected="true";return;}
      if(message.type!=="navigate")return;
      navigatePage(message.page);
      socket.send(JSON.stringify({type:"ack",id:message.id}));
      window.focus();
    };
    socket.onclose=()=>{delete document.body.dataset.desktopConnected;retry=setTimeout(connect,1500);};
    socket.onerror=()=>socket.close();
  };
  const active=()=>{if(socket?.readyState===WebSocket.OPEN)socket.send(JSON.stringify({type:"active"}));};
  window.addEventListener("focus",active);
  document.addEventListener("visibilitychange",()=>{if(!document.hidden)active();});
  window.addEventListener("pagehide",()=>{clearTimeout(retry);if(socket){socket.onclose=null;socket.close();}});
  window.addEventListener("pageshow",event=>{if(event.persisted)connect();});
  connect();
}
connectDesktopNavigation();
