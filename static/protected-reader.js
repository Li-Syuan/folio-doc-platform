for (const name of ['copy','cut','contextmenu','dragstart']) document.addEventListener(name,e=>e.preventDefault());
document.addEventListener('keydown',e=>{if((e.ctrlKey||e.metaKey)&&['c','x','p','s'].includes(e.key.toLowerCase()))e.preventDefault();});
