// Move a single selection light between destinations; layout remains native.
const reduced = matchMedia("(prefers-reduced-motion: reduce)");
const nav = document.querySelector(".nav-list");
const light = document.createElement("i");
light.className = "nav-light";
light.setAttribute("aria-hidden","true");
nav.prepend(light);
let previous;
function align(animate=false) {
  const active=nav.querySelector(".active");
  light.hidden=!active;
  if(!active) { previous=null; return; }
  const x=active.offsetLeft,y=active.offsetTop;
  Object.assign(light.style,{width:active.offsetWidth+"px",height:active.offsetHeight+"px",transform:`translate(${x}px,${y}px)`});
  if(animate && previous && !reduced.matches && (previous.x!==x || previous.y!==y)) {
    light.getAnimations().forEach(a=>a.cancel());
    light.animate([{transform:`translate(${previous.x}px,${previous.y}px)`},{transform:`translate(${x}px,${y}px)`}],
      {duration:410,easing:"cubic-bezier(.17,.88,.24,1.08)"});
  }
  previous={x,y};
}
new ResizeObserver(()=>align()).observe(nav);
export function reveal(panel) {
  align(true);
  if (!panel || reduced.matches) return;
  const nodes=[...panel.children].filter(n=>n.offsetHeight>0).slice(0,7);
  nodes.forEach((node,i)=>{
    node.animate([{opacity:.4,transform:"translateY(9px)"},{opacity:1,transform:"translateY(0)"}],
      {duration:365,delay:Math.min(i,4)*36,easing:"cubic-bezier(.2,.75,.23,1)",fill:"backwards"});
  });
}
document.addEventListener("toggle",e=>{
  if (e.target.tagName==="DETAILS" && e.target.open && !reduced.matches) {
    [...e.target.children].slice(1,9).forEach((child,i)=>child.animate(
      [{opacity:0,translate:"0 -5px"},{opacity:1,translate:"0 0"}],
      {duration:240,delay:i*16,fill:"backwards",easing:"ease-out"}));
  }
},true);
