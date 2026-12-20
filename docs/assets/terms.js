(() => {
  if (window.irTerms) return;
  window.irTerms = true;
  const pop = document.createElement("div");
  pop.className = "ir-pop";
  pop.hidden = true;
  pop.setAttribute("aria-hidden", "true");
  document.body.append(pop);
  let current, touched, timer, cache;
  const close = () => {
    clearTimeout(timer);
    current = touched = null;
    pop.hidden = true;
  };
  const place = () => {
    if (!current) return;
    const r = current.getBoundingClientRect();
    const top = r.bottom + 5;
    const y = top + pop.offsetHeight <= innerHeight - 8 ? top : r.top - pop.offsetHeight - 5;
    pop.style.top = Math.max(8,Math.min(innerHeight-pop.offsetHeight-8,y))+"px";
    pop.style.left = Math.max(12,Math.min(document.documentElement.clientWidth-pop.offsetWidth-12,r.left-10))+"px";
  };
  const show = (a, tap=false) => {
    clearTimeout(timer);
    if (!a.dataset.meaning) return;
    current = a;
    pop.replaceChildren();
    const title = document.createElement("strong");
    title.textContent = a.dataset.label;
    pop.append(title,a.dataset.meaning);
    if (tap) {
      const hint = document.createElement("small");
      hint.textContent = "Tap the term again for an example.";
      pop.append(hint);
    }
    pop.hidden = false;
    place();
  };
  const later = () => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (!pop.matches(":hover") && current !== document.activeElement) close();
    },250);
  };
  pop.addEventListener("pointerenter",()=>clearTimeout(timer));
  pop.addEventListener("pointerleave",later);
  document.addEventListener("keydown",e=>{ if (e.key==="Escape" || e.key==="Tab") close() },true);
  document.addEventListener("pointerdown",e=>{
    if (!pop.contains(e.target) && !e.target.closest(".ir-term")) close();
  },true);
  window.addEventListener("resize",place);
  window.addEventListener("scroll",()=>{if (current && current===document.activeElement && current.getBoundingClientRect().bottom>0 && current.getBoundingClientRect().top<innerHeight) place(); else close()});
  window.addEventListener("hashchange",close);
  // Read each definition from the first paragraph under its glossary heading.
  // Keep ordinary links usable if the glossary is unavailable.
  const mount = async () => {
    close();
    const terms = [...document.querySelectorAll("a.ir-term:not([data-meaning])")];
    if (!terms.length) return;
    let glossary = document.querySelector("#glossary-source");
    if (!glossary) {
      try {
        cache ??= fetch(terms[0].href.split("#")[0]).then(r=>{
          if (!r.ok) throw Error();
          return r.text();
        }).then(s=>new DOMParser().parseFromString(s,"text/html"));
        glossary = await cache;
      } catch { cache = null; return; }
    }
    for (const a of terms) {
      if (!a.isConnected || a.dataset.meaning) continue;
      const id = a.hash.slice(1);
      const h = glossary.querySelector("h2#"+CSS.escape(id));
      const def = h?.nextElementSibling;
      if (!def?.matches("p")) continue;
      const sr = document.createElement("span");
      sr.className = "ir-sr"; sr.hidden = true;
      sr.id = "ir-def-"+id+"-"+document.querySelectorAll(".ir-sr").length;
      sr.textContent = a.dataset.meaning = def.textContent.trim();
      a.dataset.label = h.textContent.replace("¶","").trim();
      a.after(sr);
      a.setAttribute("aria-describedby",sr.id);
      a.addEventListener("focus",()=>show(a));
      a.addEventListener("blur",()=>{if (current===a) close()});
      a.addEventListener("pointerenter",e=>{if(e.pointerType==="mouse") show(a)});
      a.addEventListener("pointerleave",e=>{if(e.pointerType==="mouse") later()});
      // Use the first tap to show the definition and the second to follow the link.
      let touch = false;
      a.addEventListener("pointerdown",e=>{touch=e.pointerType==="touch" || e.pointerType==="pen"});
      a.addEventListener("click",e=>{
        if (touch && e.detail && touched!==a) {
          e.preventDefault();
          e.stopPropagation();
          touched=a;
          show(a,true);
        } else close();
        touch=false;
      });
    }
  };
  // Zensical replaces the article during instant navigation.
  if (typeof document$ !== "undefined") document$.subscribe(mount);
  else mount();
})();
