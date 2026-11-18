"use strict";
/* ------------------------------------------------------------------
 * 记忆 · 3D 神经网络（原生 WebGL，自包含 / 离线 / 零依赖）
 * 每条记忆 = 一个发光神经元；连线 = 余弦近邻；点节点看它和谁挨着
 * ------------------------------------------------------------------ */
const MemNet = (function(){
  const reducedMotion=window.matchMedia("(prefers-reduced-motion: reduce)");
  const KIND_ORDER=["identity","value","fact","procedural","topic","event","impression"];
  const KIND={
    identity:   {c:[0.42,0.72,1.00],t:"身份"},
    value:      {c:[0.96,0.78,0.40],t:"价值观"},
    fact:       {c:[0.55,0.82,0.48],t:"事实/偏好"},
    procedural: {c:[0.38,0.88,0.82],t:"流程/技能"},
    topic:      {c:[0.96,0.56,0.76],t:"话题"},
    event:      {c:[0.70,0.56,0.92],t:"事件"},
    impression: {c:[0.92,0.68,0.48],t:"印象"},
    other:      {c:[0.70,0.76,0.92],t:"其他"}};
  const MAX_NODES=Number(document.body.dataset.memMaxNodes);

  /* ---- 最小 mat4（列主序） ---- */
  function ident(){return new Float32Array([1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1]);}
  function persp(fovy,asp,n,f){const t=1/Math.tan(fovy/2),nf=1/(n-f);
    return new Float32Array([t/asp,0,0,0,0,t,0,0,0,0,(f+n)*nf,-1,0,0,2*f*n*nf,0]);}
  function mul(a,b){const o=new Float32Array(16);
    for(let c=0;c<4;c++)for(let r=0;r<4;r++)
      o[c*4+r]=a[r]*b[c*4]+a[4+r]*b[c*4+1]+a[8+r]*b[c*4+2]+a[12+r]*b[c*4+3];
    return o;}
  function rotY(m,r){const c=Math.cos(r),s=Math.sin(r),R=ident();
    R[0]=c;R[2]=s;R[8]=-s;R[10]=c;return mul(m,R);}
  function rotX(m,r){const c=Math.cos(r),s=Math.sin(r),R=ident();
    R[5]=c;R[6]=s;R[9]=-s;R[10]=c;return mul(m,R);}
  function tr(m,v){const x=v[0],y=v[1],z=v[2];
    return [m[0]*x+m[4]*y+m[8]*z+m[12],m[1]*x+m[5]*y+m[9]*z+m[13],
            m[2]*x+m[6]*y+m[10]*z+m[14],m[3]*x+m[7]*y+m[11]*z+m[15]];}

  /* ---- 着色器 ---- */
  const VS=`attribute vec3 aPos;attribute vec4 aColor;attribute float aGlow;
    uniform mat4 uMVP;uniform float uScale;
    varying vec4 vColor;varying float vGlow;
    void main(){vec4 p=uMVP*vec4(aPos,1.0);gl_Position=p;
      gl_PointSize=aColor.w*uScale*(16.0/max(p.w,0.1));
      vColor=vec4(aColor.rgb,1.0);vGlow=aGlow;}`;
  const FS=`precision mediump float;varying vec4 vColor;varying float vGlow;
    void main(){vec2 uv=gl_PointCoord*2.0-1.0;float d=length(uv);
      if(d>1.0)discard;
      float core=smoothstep(0.24,0.0,d);
      float mid=smoothstep(0.78,0.0,d);
      float halo=exp(-d*2.4)*0.7;
      vec3 bright=min(vColor.rgb*1.35+0.22,vec3(1.0));
      vec3 col=mix(vColor.rgb,bright,core);
      float a=clamp(core+mid*0.5+halo*0.4,0.0,1.0)*vGlow;
      gl_FragColor=vec4(col,a);}`;
  const LVS=`attribute vec3 aStart;attribute vec3 aEnd;attribute float aFlag;attribute vec4 aColor;
    uniform mat4 uMVP;uniform vec2 uRes;uniform float uWidth;
    varying vec4 vColor;varying float vSide;
    void main(){
      /* aFlag: 0/1 = 起点朝下/朝上，2/3 = 终点朝下/朝上 */
      vColor=aColor;
      float which=step(1.5,aFlag);
      float side=(mod(aFlag,2.0)<0.5)?-1.0:1.0;
      vSide=side;
      vec4 cs=uMVP*vec4(aStart,1.0),ce=uMVP*vec4(aEnd,1.0);
      if(cs.w<=0.0||ce.w<=0.0){gl_Position=vec4(0.0,0.0,0.0,0.0);return;}
      vec2 ps=cs.xy/cs.w,pe=ce.xy/ce.w;
      vec2 dv=(pe-ps)*uRes*0.5;
      float len=length(dv);
      vec2 dir=vec2(1.0,0.0);
      if(len>0.001)dir=dv/len;
      vec2 nrm=vec2(-dir.y,dir.x);
      vec2 p=mix(ps,pe,which)+nrm*side*(uWidth*0.5)/(uRes*0.5);
      float w=mix(cs.w,ce.w,which);
      gl_Position=vec4(p*w,mix(cs.z,ce.z,which),w);
    }`;
  const LFS=`precision mediump float;varying vec4 vColor;varying float vSide;
    uniform float uAlpha;uniform float uCore;uniform float uEdge0;uniform float uEdge1;
    void main(){
      float d=abs(vSide);
      float body=1.0-smoothstep(uEdge0,uEdge1,d);
      float core=uCore*(1.0-smoothstep(0.0,0.4,d));
      vec3 col=mix(vColor.rgb,min(vColor.rgb*1.45+0.28,vec3(1.0)),core);
      gl_FragColor=vec4(col,vColor.a*body*uAlpha);
    }`;

  /* ---- 状态 ---- */
  let gl,canvas,prog,lprog;
  let nodes=[],segs=[],edgeLinks=[];
  let layoutKind="kind";
  let graphMode="neighbors";
  let graphReason="";
  let rotXv=0.25,rotYv=0,dist=16,dragging=false,last=[0,0],hover=-1,selected=-1,hovering=false;
  let kindFilter=null;
  let raf=0,running=false,pxr=1,mvp=ident();
  let nbPos,nbCol,nbGlow,ebSt,ebEn,ebSf,ebCol,nodeCount=0,edgeVCount=0,ready=false;

  function shader(t,s){const o=gl.createShader(t);gl.shaderSource(o,s);gl.compileShader(o);
    if(!gl.getShaderParameter(o,gl.COMPILE_STATUS))throw new Error(gl.getShaderInfoLog(o));return o;}
  function program(vs,fs){const p=gl.createProgram();
    gl.attachShader(p,shader(gl.VERTEX_SHADER,vs));
    gl.attachShader(p,shader(gl.FRAGMENT_SHADER,fs));gl.linkProgram(p);
    if(!gl.getProgramParameter(p,gl.LINK_STATUS))throw new Error(gl.getProgramInfoLog(p));return p;}

  function norm(v){const l=Math.hypot(v[0],v[1],v[2])||1;return [v[0]/l,v[1]/l,v[2]/l];}
  function fiboDir(i,n){const k=i+0.5,g=Math.PI*(3-Math.sqrt(5));
    const phi=Math.acos(1-2*k/n),theta=g*i;
    return [Math.sin(phi)*Math.cos(theta),Math.cos(phi),Math.sin(phi)*Math.sin(theta)];}

  function _graphReason(data, graph){
    if(!(data&&data.ok)) return "记忆 sidecar 没在跑";
    if(!graph||!graph.ok) return (graph&&graph.reason)||"sidecar 没给出语义向量（向量索引没建起来或已关闭）";
    const n=(graph.nodes||[]).length;
    if(n<=1) return "只有 "+n+" 张记忆卡，画不出语义图";
    return "语义图不可用";
  }

  function build(data){
    const all=(data&&data.items)||[];
    const graph=(data&&data.graph)||null;
    const byId={};
    all.forEach(m=>{byId[m.id]=m;});

    const real=!!(graph&&graph.ok&&Array.isArray(graph.nodes)&&graph.nodes.length>1);
    /* 语义图拿不到时，**说清楚在看的是哪一种图** —— 分类图长得像语义图，
       但连线只表示「同类」，意思完全不一样。 */
    graphReason=real?"":_graphReason(data,graph);
    let list=all.slice().sort((a,b)=>(b.importance||0)-(a.importance||0));
    if(list.length>MAX_NODES)list=list.slice(0,MAX_NODES);
    const keep=new Set(list.map(x=>x.id));

    nodes=[];
    edgeLinks=[];
    segs=[];

    if(real){
      /* 位置由向量主成分给出，意思相近的卡自然挨在一起 */
      const index={};
      graph.nodes.forEach(function(g){
        const m=byId[g.id];
        if(!m||!keep.has(g.id))return;
        const kd=m.kind||"fact";
        const k=KIND[kd]?kd:"other";
        const imp=Math.max(0,Math.min(1,Number(m.importance)||0));
        const pos=[Number(g.x)||0,Number(g.y)||0,Number(g.z)||0];
        index[g.id]=nodes.length;
        nodes.push({id:g.id,kind:k,pos:pos,size:11+imp*17,glow:0.85+imp*0.15,imp:imp,m:m});
      });
      /* 每个节点最多 5 个语义邻居，避免全连接时连线爆炸。
         贪心选边：按权重降序遍历，只有两端都还没满 5 个邻居才保留这条边 */
      const MAX_NEIGHBORS = 5;
      const degree = {};  // 每个节点当前邻居数
      const allEdges = [];
      (graph.edges||[]).forEach(function(e){
        const ia=index[e.a],ib=index[e.b];
        if(ia===undefined||ib===undefined)return;
        const w=Math.max(0,Math.min(1,Number(e.w)||0));
        allEdges.push({a:e.a,b:e.b,w:w,ia:ia,ib:ib});
      });
      allEdges.sort((x,y)=>y.w-x.w);  // 权重高的优先选
      const keptEdges = [];
      allEdges.forEach(function(e){
        if((degree[e.a]||0)>=MAX_NEIGHBORS)return;
        if((degree[e.b]||0)>=MAX_NEIGHBORS)return;
        degree[e.a]=(degree[e.a]||0)+1;
        degree[e.b]=(degree[e.b]||0)+1;
        keptEdges.push(e);
      });
      keptEdges.forEach(function(link){
        const c=KIND[nodes[link.ia].kind].c;
        segs.push({a:nodes[link.ia].pos,b:nodes[link.ib].pos,
          col:[c[0],c[1],c[2],0.26+link.w*0.6],link:link});
        edgeLinks.push(link);
      });
    }else{
      /* 没有向量时的退路：按 kind 摆球面，位置只表示分类 */
      const wanted=list.filter(m=>keep.has(m.id));
      const kinds=KIND_ORDER.filter(k=>wanted.some(m=>(m.kind||"fact")===k));
      const dir={};
      kinds.forEach((k,i)=>{dir[k]=fiboDir(i,Math.max(kinds.length,1));});
      const R=8.5,counters={};
      wanted.forEach(function(m){
        let kd=m.kind||"fact";
        if(!KIND[kd]){
          if(!dir[kd])dir[kd]=fiboDir(Object.keys(dir).length%5,5);
        }
        const k=KIND[kd]?kd:"other";
        const d0=dir[kd];
        counters[kd]=(counters[kd]||0)+1;
        const j=counters[kd]-1,a=j*2.399,spread=0.62;
        const off=[Math.cos(a)*spread,Math.sin(a*1.6)*spread,Math.sin(a)*spread];
        const v=norm([d0[0]+off[0],d0[1]+off[1],d0[2]+off[2]]);
        const imp=Math.max(0,Math.min(1,Number(m.importance)||0));
        const r=R-imp*2.2+(j%4)*0.3;
        nodes.push({id:m.id,kind:k,pos:[v[0]*r,v[1]*r,v[2]*r],
          size:11+imp*17,glow:0.85+imp*0.15,imp:imp,m:m});
      });
      /* 中心光球：各分类的汇合点 */
      nodes.forEach(function(n){
        const c=KIND[n.kind].c;
        segs.push({a:n.pos,b:[0,0,0],col:[c[0],c[1],c[2],0.16],link:null});
      });
      /* 同类的连一颗最近邻，只表达「同类」不算语义 */
      const group={};
      nodes.forEach(n=>{(group[n.kind]=group[n.kind]||[]).push(n);});
      nodes.forEach(function(n){
        let best=null,bd=1e9;
        for(const p of group[n.kind]){if(p===n)continue;
          const d=(p.pos[0]-n.pos[0])**2+(p.pos[1]-n.pos[1])**2+(p.pos[2]-n.pos[2])**2;
          if(d<bd){bd=d;best=p;}}
        if(best&&String(n.id)<String(best.id)){
          const link={a:n.id,b:best.id,w:0,ia:nodes.indexOf(n),ib:nodes.indexOf(best)};
          edgeLinks.push(link);
          const c=KIND[n.kind].c;
          segs.push({a:n.pos,b:best.pos,col:[c[0],c[1],c[2],0.3],link:link});
        }
      });
    }
    layoutKind=real?"semantic":"kind";
    graphMode=real?((graph&&graph.mode)||"neighbors"):"kind";
  }

  function setBuf(b,d){if(!b)b=gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER,b);gl.bufferData(gl.ARRAY_BUFFER,d,gl.DYNAMIC_DRAW);return b;}

  /* 选中节点时把它和它的近邻点亮；按类型筛选时把这一类连成一张网，其余节点保持原样 */
  function uploadNodes(){
    const hub=layoutKind!=="semantic";
    const total=nodes.length+(hub?1:0);
    const pos=new Float32Array(total*3),col=new Float32Array(total*4),glow=new Float32Array(total);
    const sel=selected>=0&&nodes[selected]?nodes[selected].id:null;
    const near={};
    if(sel){
      edgeLinks.forEach(function(e){
        if(e.a===sel)near[e.b]=1;
        else if(e.b===sel)near[e.a]=1;
      });
    }
    /* 类型筛选分两层：本类节点是一级（加亮+发光），与本类直接相连的节点是二级（略亮）。
       「话题」「事件」这种只有一两条的类型，光靠自己连不成网，得靠二级邻居把网撑起来。 */
    const ring={};
    if(kindFilter){
      edgeLinks.forEach(function(e){
        const na=nodes[e.ia],nb=nodes[e.ib];
        if(!na||!nb)return;
        if(na.kind===kindFilter&&nb.kind!==kindFilter)ring[e.b]=1;
        if(nb.kind===kindFilter&&na.kind!==kindFilter)ring[e.a]=1;
      });
    }
    nodes.forEach((n,i)=>{const c=KIND[n.kind].c;
      pos[i*3]=n.pos[0];pos[i*3+1]=n.pos[1];pos[i*3+2]=n.pos[2];
      /* 重要性越高，颜色越亮（向白色靠拢） */
      const imp=n.imp||0, bright=0.5+imp*0.5;
      let r=c[0]*bright+(1-bright)*0.5;
      let g=c[1]*bright+(1-bright)*0.5;
      let b=c[2]*bright+(1-bright)*0.5;
      let glowMul=1,sizeMul=1;
      if(kindFilter){
        if(n.kind===kindFilter){
          /* 真正的加亮：往白色掺、光晕和体积一起放大。
             以前 bright+=0.5 写在算完 rgb 之后，等于没加亮，只剩光晕变了 */
          r=r+(1-r)*0.42;g=g+(1-g)*0.42;b=b+(1-b)*0.42;
          glowMul=2.4;sizeMul=1.18;
        }else if(ring[n.id]){
          r=r+(1-r)*0.14;g=g+(1-g)*0.14;b=b+(1-b)*0.14;
          glowMul=1.3;
        }
      }
      col[i*4]=Math.min(1,r);col[i*4+1]=Math.min(1,g);col[i*4+2]=Math.min(1,b);
      col[i*4+3]=n.size*sizeMul*(i===selected?1.5:1);
      let gn=n.glow*glowMul*(i===selected?1.6:1);
      if(sel&&i!==selected&&near[n.id])gn*=1.25;
      glow[i]=gn;});
    if(hub){
      const ci=nodes.length;
      col[ci*4]=0.72;col[ci*4+1]=0.84;col[ci*4+2]=1.0;col[ci*4+3]=34;glow[ci]=1;
    }
    nbPos=setBuf(nbPos,pos);nbCol=setBuf(nbCol,col);nbGlow=setBuf(nbGlow,glow);
    nodeCount=total;
  }

  /* 每段连线摊成 6 个顶点、屏幕空间定宽的窄带，深色底上也看得清 */
  function uploadEdges(){
    /* 类型筛选：把这一类光点之间的线连成一张网。
       已经有真实语义边的对跳过（那条边会自己高亮），同一根线不画两遍；
       同类节点超过 12 个时不再两两全连（O(n²) 会糊成一团），改成每个节点连最近的 2 个同类，
       这样边数线性增长，网仍然连成一片。 */
    let tempSegs=[];
    if(kindFilter){
      const sameKind=nodes.filter(n=>n.kind===kindFilter);
      const c=KIND[kindFilter]?KIND[kindFilter].c:[0.7,0.7,0.7];
      const idx=new Map();nodes.forEach((n,i)=>idx.set(n,i));
      const linked={};
      edgeLinks.forEach(function(l){
        if(l.ia==null||l.ib==null)return;
        linked[Math.min(l.ia,l.ib)+"-"+Math.max(l.ia,l.ib)]=1;});
      const pairs=[];
      if(sameKind.length<=12){
        for(let i=0;i<sameKind.length;i++){
          for(let j=i+1;j<sameKind.length;j++)pairs.push([sameKind[i],sameKind[j]]);
        }
      }else{
        sameKind.forEach(function(n){
          const near=sameKind.filter(p=>p!==n).map(function(p){
              const dx=p.pos[0]-n.pos[0],dy=p.pos[1]-n.pos[1],dz=p.pos[2]-n.pos[2];
              return {p:p,d:dx*dx+dy*dy+dz*dz};})
            .sort((x,y)=>x.d-y.d).slice(0,2);
          near.forEach(function(x){pairs.push([n,x.p]);});
        });
      }
      pairs.forEach(function(p){
        const ia=idx.get(p[0]),ib=idx.get(p[1]);
        if(ia==null||ib==null)return;
        if(linked[Math.min(ia,ib)+"-"+Math.max(ia,ib)])return;
        tempSegs.push({
          a:p[0].pos,
          b:p[1].pos,
          col:[c[0],c[1],c[2],0.62],  /* 同类网用本色半透明：亮过真实语义边就分不清哪条是算出来的 */
          link:null,
          temp:true
        });
      });
    }
    const allSegs=segs.concat(tempSegs);
    const vc=allSegs.length*6;
    const st=new Float32Array(vc*3),en=new Float32Array(vc*3),sf=new Float32Array(vc),cl=new Float32Array(vc*4);
    const sel=selected>=0&&nodes[selected]?nodes[selected].id:null;
    const flags=[0,2,3,0,3,1];
    allSegs.forEach(function(s,i){
      let r=s.col[0],g=s.col[1],b=s.col[2],a=s.col[3];
      if(s.link&&sel){
        if(s.link.a===sel||s.link.b===sel){
          a=Math.min(1,a*2.4+0.25);
          r=Math.min(1,r+0.22);g=Math.min(1,g+0.22);b=Math.min(1,b+0.22);
        }
      }
      /* 类型筛选：本类之间是主网（强高亮），本类连出去的辐射边中等高亮，其余边保持原样 */
      if(kindFilter && s.link){
        const na=nodes[s.link.ia], nb=nodes[s.link.ib];
        if(na&&nb){
          if(na.kind===kindFilter && nb.kind===kindFilter){
            a=Math.min(1,a*2.4+0.3);
            r=Math.min(1,r+0.26); g=Math.min(1,g+0.26); b=Math.min(1,b+0.26);
          }else if(na.kind===kindFilter || nb.kind===kindFilter){
            a=Math.min(0.95,a*1.7+0.16);
            r=Math.min(1,r+0.1); g=Math.min(1,g+0.1); b=Math.min(1,b+0.1);
          }
        }
      }
      for(let k=0;k<6;k++){
        const vi=i*6+k;
        st[vi*3]=s.a[0];st[vi*3+1]=s.a[1];st[vi*3+2]=s.a[2];
        en[vi*3]=s.b[0];en[vi*3+1]=s.b[1];en[vi*3+2]=s.b[2];
        sf[vi]=flags[k];
        cl[vi*4]=r;cl[vi*4+1]=g;cl[vi*4+2]=b;cl[vi*4+3]=a;
      }
    });
    ebSt=setBuf(ebSt,st);ebEn=setBuf(ebEn,en);ebSf=setBuf(ebSf,sf);ebCol=setBuf(ebCol,cl);
    edgeVCount=vc;
  }

  function uploadGL(){uploadNodes();uploadEdges();}

  function resize(){
    const dpr=Math.min(window.devicePixelRatio||1,1.5),w=canvas.clientWidth,h=canvas.clientHeight;
    if(canvas.width!==Math.round(w*dpr)||canvas.height!==Math.round(h*dpr)){
      canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr);
      gl.viewport(0,0,canvas.width,canvas.height);}
    pxr=dpr;
  }
  function attrib(p,name,b,sz){const loc=gl.getAttribLocation(p,name);
    gl.bindBuffer(gl.ARRAY_BUFFER,b);gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc,sz,gl.FLOAT,false,0,0);}
  function frame(){
    if(!reducedMotion.matches&&!dragging)rotYv+=0.0016;
    resize();
    gl.clearColor(0,0,0,0);gl.clear(gl.COLOR_BUFFER_BIT);
    gl.enable(gl.BLEND);gl.disable(gl.DEPTH_TEST);
    let m=ident();m=rotY(m,rotYv);m=rotX(m,rotXv);
    const view=ident();view[14]=-dist;
    mvp=mul(persp(50*Math.PI/180,canvas.width/canvas.height,.1,100),mul(view,m));
    gl.useProgram(lprog);
    gl.uniformMatrix4fv(gl.getUniformLocation(lprog,"uMVP"),false,mvp);
    gl.uniform2f(gl.getUniformLocation(lprog,"uRes"),canvas.width,canvas.height);
    const lw=gl.getUniformLocation(lprog,"uWidth"),la=gl.getUniformLocation(lprog,"uAlpha");
    const lc=gl.getUniformLocation(lprog,"uCore"),le0=gl.getUniformLocation(lprog,"uEdge0"),
          le1=gl.getUniformLocation(lprog,"uEdge1");
    attrib(lprog,"aStart",ebSt,3);attrib(lprog,"aEnd",ebEn,3);
    attrib(lprog,"aFlag",ebSf,1);attrib(lprog,"aColor",ebCol,4);
    /* 外圈辉光 */
    gl.uniform1f(lw,10.0*pxr);gl.uniform1f(la,0.22);gl.uniform1f(lc,0);
    gl.uniform1f(le0,0.0);gl.uniform1f(le1,1.0);
    gl.blendFunc(gl.SRC_ALPHA,gl.ONE);
    gl.drawArrays(gl.TRIANGLES,0,edgeVCount);
    /* 亮线本体 */
    gl.uniform1f(lw,2.6*pxr);gl.uniform1f(la,1.0);gl.uniform1f(lc,1);
    gl.uniform1f(le0,0.45);gl.uniform1f(le1,1.0);
    gl.blendFunc(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA);
    gl.drawArrays(gl.TRIANGLES,0,edgeVCount);

    gl.useProgram(prog);
    gl.blendFunc(gl.SRC_ALPHA,gl.ONE);
    gl.uniformMatrix4fv(gl.getUniformLocation(prog,"uMVP"),false,mvp);
    gl.uniform1f(gl.getUniformLocation(prog,"uScale"),pxr);
    attrib(prog,"aPos",nbPos,3);attrib(prog,"aColor",nbCol,4);attrib(prog,"aGlow",nbGlow,1);
    gl.drawArrays(gl.POINTS,0,nodeCount);
  }
  function loop(){if(!running)return;frame();raf=requestAnimationFrame(loop);}
  function start(){if(running||!ready)return;running=true;loop();}
  function stop(){running=false;if(raf)cancelAnimationFrame(raf);raf=0;}

  function pickAt(x,y){
    const w=canvas.clientWidth,h=canvas.clientHeight;let best=-1,bd=1e9;
    for(let i=0;i<nodes.length;i++){
      const p=tr(mvp,nodes[i].pos);if(p[3]<=0)continue;
      const sx=(p[0]/p[3]*0.5+0.5)*w,sy=(1-(p[1]/p[3]*0.5+0.5))*h;
      const approx=nodes[i].size*pxr*(16/p[3]);
      const d=Math.hypot(x-sx,y-sy),hitR=Math.max(approx*0.65,13);
      if(d<hitR&&d<bd){bd=d;best=i;}}
    return best;
  }
  function neighborsOf(id){
    const out=[];
    edgeLinks.forEach(function(e){
      let other=null,w=e.w;
      if(e.a===id){other=e.b;}else if(e.b===id){other=e.a;}
      if(other===null)return;
      const t=nodes[e.a===id?e.ib:e.ia];
      if(t)out.push({node:t,w:w});
    });
    out.sort(function(a,b){return b.w-a.w;});
    return out;
  }
  function clearSelection(){
    if(selected<0)return;
    selected=-1;
    uploadNodes();uploadEdges();
    const el=document.getElementById("memNodeDetail");
    if(el)el.style.display="none";
  }
  function select(i){
    const n=nodes[i],m=n.m,c=KIND[n.kind];
    const rgb=c.c.map(v=>Math.round(v*255)).join(",");
    selected=i;uploadNodes();uploadEdges();
    const el=document.getElementById("memNodeDetail");
    const near=neighborsOf(n.id);
    const semantic=layoutKind==="semantic";
    const nearTitle=semantic?"语义近邻":"同类邻居";
    const nearHtml=near.length
      ? '<div class="nd-section"><div class="nd-section-t">'+nearTitle+'</div>'+
        near.slice(0,6).map(function(x){
          return '<button type="button" class="nd-near" data-id="'+esc(x.node.id)+'" data-kind="'+x.node.kind+'" data-content="'+esc(x.node.m.content)+'">'+
            '<span class="nd-near-k k-'+x.node.kind+'"></span>'+
            '<span class="nd-near-t">'+esc(x.node.m.content)+'</span>'+
            (semantic
              ? '<span class="nd-near-w">'+Math.round(x.w*100)+'%</span>' : '')+
            '</button>';}).join("")+'</div>'
      : (semantic
          ? '<div class="nd-section"><div class="nd-section-t">'+nearTitle+'</div>'
            +'<div class="nd-empty">没有语义上够近的其它记忆。</div></div>' : '');
    el.style.display="block";
    document.getElementById("memReset").style.right="330px";
    el.innerHTML='<div class="nd-head"><span class="cat-tag" style="background:rgba('+rgb+',.2);color:rgb('+rgb+')">'+c.t+'</span><b>记忆详情</b>'
      +'<button class="nd-close" id="ndClose">关闭</button></div>'
      +'<div class="nd-content">'+esc(m.content)+'</div>'
      +'<div class="nd-meta"><span>重要性 '+Number(m.importance||0).toFixed(2)+'</span>'
      +'<span>命中 '+(m.hit_count||0)+'</span><span>创建 '+fmtTime(m.created_at)+'</span>'
      +(m.category?'<span>分类 '+esc(m.category)+'</span>':"")+'</div>'
      +nearHtml;
    el.querySelectorAll(".nd-near").forEach(function(btn){
      btn.onclick=function(){
        const k=nodes.findIndex(function(x){return x.id===btn.dataset.id;});
        if(k>=0)select(k);
      };
      /* 悬浮显示完整内容，复用 mem-tip 深色浮层 */
      btn.onmouseenter=function(){
        const tip=document.getElementById("memTip");
        const kd=btn.dataset.kind||"other";
        const c=KIND[kd]||KIND.other;
        const rgb=c.c.map(v=>Math.round(v*255)).join(",");
        tip.innerHTML='<span class="tip-kind" style="background:rgba('+rgb+',.22);color:rgb('+rgb+')">'+c.t+'</span>'
          +'<div class="tip-text">'+esc(btn.dataset.content)+'</div>';
        const rect=btn.getBoundingClientRect();
        const canvasRect=document.getElementById("memCanvas").getBoundingClientRect();
        tip.style.left=(rect.left-canvasRect.left+20)+"px";
        tip.style.top=(rect.top-canvasRect.top-10)+"px";
        tip.classList.add("show");
      };
      btn.onmouseleave=function(){
        document.getElementById("memTip").classList.remove("show");
      };
    });
    document.getElementById("ndClose").onclick=function(){
      el.style.display="none";
      document.getElementById("memReset").style.right="14px";
      clearSelection();};
  }
  function bind(){
    const tip=document.getElementById("memTip");
    function showTip(i,x,y){const n=nodes[i],m=n.m,c=KIND[n.kind];
      const rgb=c.c.map(v=>Math.round(v*255)).join(",");
      tip.innerHTML='<span class="tip-kind" style="background:rgba('+rgb+',.22);color:rgb('+rgb+')">'+c.t+'</span>'
        +'<div class="tip-text">'+esc(m.content)+'</div>'
        +'<div class="tip-meta">重要性 '+Number(m.importance||0).toFixed(2)+' · 命中 '+(m.hit_count||0)+' · '+fmtTime(m.created_at)+'</div>';
      tip.classList.add("show");
      let tx=x+14,ty=y+14;
      if(tx+280>canvas.clientWidth)tx=x-280;
      if(ty+120>canvas.clientHeight)ty=canvas.clientHeight-120;
      tip.style.left=tx+"px";tip.style.top=ty+"px";}
    function hideTip(){tip.classList.remove("show");hover=-1;}
    let moved=0;
    canvas.addEventListener("mousedown",function(e){
      const r=canvas.getBoundingClientRect();
      dragging=true;moved=0;last=[e.clientX-r.left,e.clientY-r.top];
      canvas.classList.add("dragging");});
    window.addEventListener("mousemove",function(e){
      const r=canvas.getBoundingClientRect(),x=e.clientX-r.left,y=e.clientY-r.top;
      if(dragging){moved+=Math.abs(x-last[0])+Math.abs(y-last[1]);
        rotYv+=(x-last[0])*0.01;rotXv+=(y-last[1])*0.01;
        rotXv=Math.max(-1.4,Math.min(1.4,rotXv));last=[x,y];hideTip();
      }else if(x>=0&&y>=0&&x<=r.width&&y<=r.height){
        const i=pickAt(x,y);hover=i;if(i>=0)showTip(i,x,y);else hideTip();}});
    window.addEventListener("mouseup",function(e){
      if(!dragging)return;
      dragging=false;canvas.classList.remove("dragging");
      if(moved<6){
        const r=canvas.getBoundingClientRect();
        const x=e.clientX-r.left,y=e.clientY-r.top;
        if(x>=0&&y>=0&&x<=r.width&&y<=r.height){
          const i=pickAt(x,y);
          if(i>=0){select(i);hideTip();}
          else clearSelection();      /* 点空白 → 恢复所有连线 */
        }}});
    canvas.addEventListener("mouseenter",function(){hovering=true;});
    canvas.addEventListener("mouseleave",function(){hovering=false;hideTip();});
    canvas.addEventListener("wheel",function(e){e.preventDefault();
      dist=Math.max(8,Math.min(42,dist*(1+Math.sign(e.deltaY)*0.08)));},{passive:false});
    document.getElementById("memReset").addEventListener("click",function(){
      rotXv=0.25;rotYv=0;dist=16;});
  }
  function legend(){
    /* 每行带上这一类真实的光点数：0 个就置灰，别让人点了以后以为网没出来 */
    const counts={};nodes.forEach(n=>{counts[n.kind]=(counts[n.kind]||0)+1;});
    const rows=KIND_ORDER.map(function(k){
      const c=counts[k]||0;
      const active=kindFilter===k?' active':'';
      const off=c?'':' off';
      return '<div class="lg-row'+active+off+'" data-kind="'+k+'" data-count="'+c+'">'
        +'<span class="lg-dot k-'+k+'"></span>'+KIND[k].t
        +'<span class="lg-n">'+c+'</span></div>';}).join("");
    const note=layoutKind==="semantic"
      ? (graphMode==="all"
          ? '位置 = 向量主成分 · 连线 = 全部相似关系'
          : '位置 = 向量主成分 · 连线 = 余弦近邻')
      : '分类图：同类记忆相连，不代表语义关系';
    document.getElementById("memLegend").innerHTML=rows
      +'<div class="lg-note">'+note+'<br>拖拽旋转 · 滚轮缩放 · 点击节点看近邻'
      +'<br>选择类别，突出对应记忆</div>';
    document.querySelectorAll('#memLegend .lg-row').forEach(function(el){
      el.addEventListener('click',function(){
        const k=this.dataset.kind;
        if(!Number(this.dataset.count||0))return;   /* 这一类还没有记忆，点不出网 */
        kindFilter = (kindFilter===k) ? null : k;
        legend(); uploadNodes(); uploadEdges(); refreshBadge();
      });
    });
  }
  /* badge 只在这一处写文案：筛选状态和默认状态都管，取消筛选后不会停在「筛选：xxx」 */
  function refreshBadge(){
    const badge=document.getElementById("memGraphBadge");
    if(!badge)return;
    if(!nodes.length){badge.textContent="";badge.style.display="none";return;}
    badge.style.display="";
    badge.title=layoutKind==="semantic"?"":graphReason;
    if(kindFilter){
      const core=nodes.filter(n=>n.kind===kindFilter).length;
      const ring={};
      edgeLinks.forEach(function(e){
        const na=nodes[e.ia],nb=nodes[e.ib];
        if(!na||!nb)return;
        if(na.kind===kindFilter&&nb.kind!==kindFilter)ring[e.b]=1;
        if(nb.kind===kindFilter&&na.kind!==kindFilter)ring[e.a]=1;
      });
      const ringN=Object.keys(ring).length;
      badge.textContent="筛选："+KIND[kindFilter].t+" · "+core+" 个光点"
        +(ringN?" + "+ringN+" 个关联":"");
      return;
    }
    badge.textContent=layoutKind==="semantic"
      ? ("语义图 · "+nodes.length+" 个节点 · "+edgeLinks.length
         +(graphMode==="all"?" 条连线（全部）":" 条语义关联"))
      : "分类图 · 语义图不可用";
  }
  function screenPoints(){
    const w=canvas.clientWidth,h=canvas.clientHeight;
    return nodes.map(function(n){const p=tr(mvp,n.pos);
      if(p[3]<=0)return null;
      return {x:(p[0]/p[3]*0.5+0.5)*w,
        y:(1-(p[1]/p[3]*0.5+0.5))*h,id:n.id};}).filter(Boolean);
  }
  function init(){
    canvas=document.getElementById("memCanvas");
    try{gl=canvas.getContext("webgl",{alpha:true,antialias:true,premultipliedAlpha:false});}
    catch(e){gl=null;}
    if(!gl){
      const empty=document.getElementById("memNetEmpty");
      empty.style.display="flex";
      empty.innerHTML='<div>当前环境无法显示网络图，仍可查看全部记忆。</div><button type="button" class="btn">查看全部记忆</button>';
      empty.querySelector("button").onclick=()=>document.querySelector('#memMode [data-mode="list"]').click();
      return false;
    }
    prog=program(VS,FS);lprog=program(LVS,LFS);
    uploadNodes();uploadEdges();
    legend();bind();ready=true;return true;
  }
  function setData(data){
    if(!ready)return;
    const keepId=(selected>=0&&nodes[selected])?nodes[selected].id:null;
    build(data);
    selected=-1;
    const empty=document.getElementById("memNetEmpty");
    if(!nodes.length){
      empty.style.display="flex";
      empty.innerHTML='<div class="ic">'+icon("brain",40)+'</div><div>'+
        (data&&data.ok?"还没有记住任何事":"记忆 sidecar 没在跑，暂无可展示的记忆")+'</div>';
    }else empty.style.display="none";
    /* 刷新后这一类可能已经没有卡了，别把一个筛不出东西的状态留着 */
    if(kindFilter && !nodes.some(n=>n.kind===kindFilter))kindFilter=null;
    legend();
    uploadGL();
    refreshBadge();
    if(keepId){
      const k=nodes.findIndex(function(x){return x.id===keepId;});
      if(k>=0)select(k);
      else document.getElementById("memNodeDetail").style.display="none";
    }
  }
  return {init:init,setData:setData,start:start,stop:stop,screenPoints:screenPoints,
    get isReady(){return ready;}};
})();
