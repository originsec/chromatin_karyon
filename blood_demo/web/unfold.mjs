import { parseExpression } from '../src/expression.mjs';

function svg(parent, tag, attrs, text) {
  const el = document.createElementNS('http://www.w3.org/2000/svg',tag);
  for (const [k,v] of Object.entries(attrs)) el.setAttribute(k,v);
  if (text !== undefined) el.textContent=text;
  parent.append(el);
  return el;
}

// Each column is one byte of the compressed frame, most significant bit on top.
function bits(parent, bytes, x,y,w,h) {
  const strip = svg(parent,'svg',{x,y,width:w,height:h,viewBox:'0 0 '+bytes.length+' 8',preserveAspectRatio:'none'});
  let path='';
  bytes.forEach((byte,i)=>{
    for(let b=0;b<8;b++) if (byte & (128>>b)) path+='M'+i+' '+b+'h.73v.7h-.73Z';
  });
  svg(strip,'path',{d:path});
}

// Space the leaves evenly, then place each parent midway across its children.
// Bound the visible depth and breadth for long user-supplied expressions.
function layout(root, maxDepth, maxLeaves) {
  let leaves=0, depth=0;
  function visit(item,level,quota) {
    depth=Math.max(depth,level);
    const branch=item.children.length;
    const collapse=branch && (level>=maxDepth || branch>quota);
    const children=[];
    if (!collapse) {
      for (const child of item.children) {
        const before=leaves;
        children.push(visit(child,level+1,quota-(branch-children.length-1)));
        quota-=leaves-before;
      }
    }
    const slot=children.length ? (children[0].slot+children.at(-1).slot)/2 : leaves++;
    const label=item.label.replace('std.f64.','');
    return {item,level,slot,children,label:collapse?'…':label.length>7?label.slice(0,6)+'…':label};
  }
  return {tree:visit(root,0,maxLeaves), depth, leaves};
}

export function diagram(svgEl,input) {
  let selection, width=0;
  function render(direction='idle') {
    if (!selection || !svgEl.clientWidth) return;
    width=svgEl.clientWidth;
    const {file,fn,tree,draft,invalid}=selection;
    const compact=width<530, font=compact?12:14;
    const funcs=file.index.functions;
    const slot=funcs.indexOf(fn);
    const frameWidth=compact?width/funcs.length-9:width*0.31-66;
    const start=compact?0:width*0.32;
    const diagramWidth=width-start;
    const {tree:root,depth,leaves}=layout(tree, Math.max(3,Math.floor(diagramWidth/72)),compact?6:7);
    const top=compact?97:27, span=Math.max(compact?126:146, leaves*34);
    const rowHeight=span/funcs.length, h=top+span;
    svgEl.setAttribute('viewBox','0 0 '+width+' '+h);
    svgEl.setAttribute('aria-label',fn.name+' · '+(invalid?'Incomplete expression':fn.param?'Syntax tree for '+input.value:'Calls '+fn.calls_fns.join(', ')));
    svgEl.replaceChildren();
    svgEl.dataset.flow=direction;
    const column=width/funcs.length;
    function title(x,y,text) {
      svg(svgEl,'text',{x,y,class:'caption'},text);
    }
    title(0,13,compact?'idx → ast':'idx');
    if (!compact) title(69,13,'ast');
    const heading=invalid?'Incomplete expression':!fn.param?'Calls':draft?'Syntax tree · draft':'Syntax tree';
    if (compact) svg(svgEl,'text',{x:width,y:13,class:'caption','text-anchor':'end'},heading);
    else title(start+diagramWidth*.18,top-14,heading);
    for (const [i,entry] of funcs.entries()) {
      const active=i===slot;
      const x=compact ? i*column+4 : 69;
      const y=compact ? 54 : top+rowHeight*(i+0.5);
      const g=svg(svgEl,'g',{class:active?'strip chosen':'strip'});
      svg(g,'text',{x:compact?x+frameWidth/2:0,y:compact?34:y+4,'text-anchor':compact?'middle':'start'},entry.name);
      bits(g,file.frame(entry),x,y-10,frameWidth,20);
    }
    const step=Math.min(190,1000/(depth+1));
    svgEl.style.setProperty('--arrival',step*(depth+1)+'ms');
    const stack=svg(svgEl,'g',{'font-size':font});
    function connect(ax,ay,bx,by,level,vertical=false) {
      const mx=(ax+bx)/2;
      const d=vertical
        ? 'M'+ax+' '+ay+' C'+[ax,ay+22,bx,ay+8,bx,ay+30].join(' ')+' V'+by
        : 'M'+ax+' '+ay+' C'+[mx,ay,mx,by,bx,by].join(' ');
      const group=svg(stack,'g',{class:'branch',style:'--delay:'+step*(direction==='in'?depth-level:level)+'ms'});
      svg(group,'path',{d,class:'thread'});
      if (direction==='in'||direction==='out') svg(group,'path',{d,class:'pulse',pathLength:100});
    }
    const stepX=(diagramWidth-(compact?64:124))/Math.max(depth,1);
    // A draft highlights the smallest subexpression containing the last keystroke.
    const cursor=Math.max(0,input.selectionStart-1);
    let recent=draft?root:null;
    while (recent) {
      const child=recent.children.find(c=>c.item.start<=cursor && cursor<c.item.end);
      if(!child) break;
      recent=child;
    }
    const last=width-(compact?30:40);
    function draw(n,parent) {
      const {item,label,slot,level,children}=n;
      const x=depth ? last-(depth-level)*stepX : start+diagramWidth*0.47;
      const y=top+(slot+.5)*span/leaves;
      const radius=Math.max(14,label.length*font*.31+5);
      if (parent) connect(parent.x+parent.radius,parent.y,x-radius,y,level);
      else if (compact) connect((funcs.indexOf(fn)+.5)*column,67,x,y-17,0,true);
      else connect(72+frameWidth,top+rowHeight*(funcs.indexOf(fn)+.5),x-radius,y,0);
      const g=svg(stack,'g',{class:'term'+(item.children.length?' op':'')+(level===0?' root':''),
        transform:'translate('+x+' '+y+')',style:'--delay:'+(level+1)*step+'ms'});
      if (recent===n) g.classList.add('recent');
      const group=svg(g,'g',{class:'glyph'});
      svg(group,'rect',{x:-radius+2,y:-12,width:radius*2-4,height:24,rx:2});
      svg(group,'text',{'text-anchor':'middle',y:font*.34},label);
      if (item.start!==undefined) {
        const snippet=input.value.slice(item.start,item.end);
        svg(group,'title',{},snippet);
        g.classList.add('selectable');
        g.setAttribute('tabindex','0');
        g.setAttribute('role','button');
        g.setAttribute('aria-label','Select '+snippet);
        g.onclick=()=>{
          input.focus({preventScroll:true});
          input.setSelectionRange(item.start,item.end);
        };
        g.onkeydown=e=>{
          if(e.key===' '||e.key==='Enter') { e.preventDefault(); g.onclick(); }
        };
      }
      for(const child of children) draw(child,{x,y,radius});
    }
    draw(root);
  }

  new ResizeObserver(()=>{if(width!==svgEl.clientWidth) render();}).observe(svgEl);
  return (file,fn,draft=false,direction='out')=>{
    let tree,invalid=false;
    if (!fn.param) tree={label:fn.name,children:fn.calls_fns.map(label=>({label,children:[]}))};
    else {
      try { tree=parseExpression(input.value,fn.param); }
      catch { tree={label:'?',children:[]}; invalid=true; }
    }
    selection={file,fn,tree,draft,invalid};
    render(direction);
  };
}
