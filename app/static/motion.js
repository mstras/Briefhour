// Briefhour UI: small movements and layout helpers. Nothing here changes data; the app works the same without it.
(() => {
  // ---- a highlight that slides to the chosen tab, segment or hour chip ----
  const kept = {};   // where a rebuilt control's highlight was, so it can continue from there
  function glide(box, sel) {
    const on = box.querySelector(sel); let g = box.querySelector(":scope > .glide");
    if (!on || !on.offsetWidth) { if (g) { g.remove(); box.classList.remove("has-glide"); } return; }   // only when needed: an observer on this box calls us
    const to = [on.offsetLeft, on.offsetTop, on.offsetWidth, on.offsetHeight];
    const put = (r) => { g.style.transform = `translate(${r[0]}px, ${r[1]}px)`; g.style.width = r[2] + "px"; g.style.height = r[3] + "px"; };
    if (!g) {
      g = document.createElement("span"); g.className = "glide"; g.setAttribute("aria-hidden", "true"); box.prepend(g);
      put(kept[box.id] || to); void g.offsetWidth; g.classList.add("live"); box.classList.add("has-glide");
    }
    put(to); if (box.id === "rpBy") kept[box.id] = to;
  }
  const watched = new WeakSet(), sizes = new ResizeObserver((list) => list.forEach((x) => x.target._glide?.()));
  function watch(box, sel) {
    if (!box || watched.has(box)) return; watched.add(box);
    box._glide = () => glide(box, sel);
    new MutationObserver(box._glide).observe(box, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ["class"] });
    sizes.observe(box); box._glide();
  }
  const nav = document.querySelector(".side nav");
  watch(nav, "button.active");
  watch(document.getElementById("timeViews"), "button.on"); watch(document.getElementById("invViews"), "button.on");
  // these two are rebuilt with their panel
  const fresh = () => { watch(document.getElementById("chips"), ".chip.on"); watch(document.getElementById("rpBy"), "button.on"); };
  new MutationObserver(fresh).observe(document.getElementById("detail"), { childList: true });
  new MutationObserver(fresh).observe(document.getElementById("rpBody"), { childList: true });
  document.fonts?.ready.then(() => nav._glide());
  // on a phone the tabs scroll sideways: keep the current one in view
  nav.addEventListener("click", (ev) => { const b = ev.target.closest("button"); if (b && nav.scrollWidth > nav.clientWidth) nav.scrollTo({ left: b.offsetLeft - (nav.clientWidth - b.offsetWidth) / 2, behavior: "smooth" }); });

  // ---- "more" menus: placed next to their button, closed after a choice ----
  document.addEventListener("beforetoggle", (ev) => {
    const m = ev.target; if (!m.classList?.contains("menu") || ev.newState !== "open") return;
    const b = m.previousElementSibling.getBoundingClientRect(), up = b.bottom > innerHeight - 200; m._at = [b.top, b.right];
    m.style.right = Math.max(8, innerWidth - b.right) + "px";
    m.style.top = up ? "auto" : b.bottom + 4 + "px"; m.style.bottom = up ? innerHeight - b.top + 4 + "px" : "auto";
  }, true);
  const drifted = () => { const m = document.querySelector(".menu:popover-open"); if (!m) return; const b = m.previousElementSibling.getBoundingClientRect(); if (Math.hypot(b.top - m._at[0], b.right - m._at[1]) > 6) m.hidePopover(); };
  const closeMenu = () => document.querySelector(".menu:popover-open")?.hidePopover();
  if (HTMLElement.prototype.hidePopover) {
    document.addEventListener("click", (ev) => { if (ev.target.closest(".menu")) closeMenu(); }, true);
    document.addEventListener("scroll", drifted, true); addEventListener("resize", closeMenu);
  }

  // ---- settings: a list of sections beside the page ----
  const body = document.getElementById("settingsBody"), list = document.getElementById("setNav");
  let later;
  new MutationObserver(() => { clearTimeout(later); later = setTimeout(() => {
    const heads = [...body.querySelectorAll(".card > h2")];
    list.replaceChildren(...heads.map((h) => {
      const b = document.createElement("button"); b.type = "button"; b.textContent = h.firstChild.textContent.trim();
      b.onclick = () => h.parentElement.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
      return b;
    }));
  }, 60); }).observe(body, { childList: true, subtree: true });
})();
