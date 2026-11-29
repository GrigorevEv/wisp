(() => {
  "use strict";
  const script = document.currentScript;
  let revision = script.dataset.revision;
  let active = null;
  let dragging = false;
  const endpoint = "/chat" + location.pathname;
  const style = document.createElement("style");
  style.textContent = `
    ::highlight(wisp-target){background:#f6d878;color:#221b0b}
    #wisp-chat{position:fixed;z-index:2147483646;box-sizing:border-box;width:min(340px,calc(100vw - 16px));
      background:Canvas;color:CanvasText;border:1px solid GrayText;border-radius:8px;padding:10px;
      font:14px/1.4 system-ui;overflow:auto;max-height:min(260px,45vh);text-align:left}
    #wisp-chat input{box-sizing:border-box;width:100%;padding:7px;font:inherit;color:inherit;background:Canvas;
      border:1px solid GrayText;border-radius:4px}
    #wisp-chat output,#wisp-chat [role=log]{display:block;white-space:pre-wrap;overflow-wrap:anywhere}
    #wisp-chat [role=log]{max-height:6em;overflow:auto}
    #wisp-chat [role=log]>div,#wisp-chat output:not(:empty){margin-bottom:6px}
    #wisp-chat button{font:inherit;margin:6px 8px 0 0;cursor:pointer}
  `;
  document.head.append(style);

  async function post(data, keepalive = false) {
    let response;
    try {
      response = await fetch(endpoint, {method:"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify(data), keepalive});
    } catch {
      throw Error("Нет связи с Wisp. Повторите запрос.");
    }
    let result;
    try { result = await response.json(); } catch { throw Error("Сервер Wisp недоступен."); }
    if (!response.ok) throw Object.assign(Error(result.error || "Ошибка запроса."), {result,status:response.status});
    return result;
  }
  function close() {
    const chat = active;
    if (!chat) return;
    active = null;
    chat.panel.remove();
    CSS.highlights.delete("wisp-target");
    if (chat.id) post({action:"close", dialog:chat.id}, true).catch(() => {});
  }
  function marker(node) {
    const prev = node?.previousSibling;
    const m = prev?.nodeType === Node.COMMENT_NODE && /^wisp-text:(\d+)$/.exec(prev.data);
    return m ? Number(m[1]) : null;
  }
  function address(range) {
    const root = document.querySelector(".wrap");
    if (!root?.contains(range.commonAncestorContainer)) return null;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let first, last;
    while (walker.nextNode()) {
      const n = walker.currentNode;
      if (marker(n) === null || !range.intersectsNode(n)) continue;
      const start = n === range.startContainer ? range.startOffset : 0;
      const end = n === range.endContainer ? range.endOffset : n.length;
      if (end <= start) continue;
      first ??= [marker(n), start];
      last = [marker(n), end];
    }
    return first && {start:first, end:last, quote:range.toString(), revision};
  }
  function position() {
    if (!active) return;
    const {range,panel} = active;
    const r = range.getBoundingClientRect();
    const box = panel.getBoundingClientRect();
    panel.style.left = Math.max(8, Math.min(r.left, innerWidth-box.width-8))+"px";
    const below = r.bottom+6;
    panel.style.top = Math.max(8, Math.min(innerHeight-box.height-8,
      below+box.height <= innerHeight || r.top < box.height+6 ? below : r.top-box.height-6))+"px";
  }
  function highlight(chat, range) {
    chat.range = range;
    CSS.highlights.set("wisp-target",new Highlight(range));
    position();
  }
  function parseView(markup) {
    return new DOMParser().parseFromString(markup,"text/html").querySelector(".wrap");
  }
  function sameKind(a,b) {
    return a && b && a.nodeType === b.nodeType && a.nodeName === b.nodeName &&
      (a.nodeType !== 1 || a.id === b.id);
  }
  // Сопоставляем авторские узлы с живыми. Движок схем добавляет в DOM свои элементы.
  function updateChildren(live, before, after) {
    if (before.isEqualNode(after)) return;
    const pairs = [];
    let cursor = live.firstChild;
    for (const old of before.childNodes) {
      let node = cursor;
      while (node && !sameKind(node,old)) node = node.nextSibling;
      if (node) cursor = node.nextSibling;
      pairs.push({old,node});
    }
    let i = 0;
    for (const fresh of after.childNodes) {
      let pair = pairs[i];
      if (pair && !sameKind(pair.old,fresh)) {
        const next = pairs.findIndex((p,j) => j > i && p.old.isEqualNode(fresh));
        if (next >= 0) {
          while (i < next) pairs[i++].node?.remove();
          pair = pairs[i];
        }
      }
      if (!pair || !sameKind(pair.old,fresh)) {
        live.insertBefore(document.importNode(fresh,true),pair?.node || null);
        continue;
      }
      i++;
      const node = pair.node;
      if (!node || pair.old.isEqualNode(fresh)) continue;
      if (fresh.nodeType !== 1) { node.data = fresh.data; continue; }
      for (const attr of pair.old.attributes) if (!fresh.hasAttribute(attr.name)) node.removeAttribute(attr.name);
      for (const attr of fresh.attributes) if (attr.value !== pair.old.getAttribute(attr.name)) node.setAttribute(attr.name,attr.value);
      updateChildren(node,pair.old,fresh);
    }
    while (i < pairs.length) pairs[i++].node?.remove();
  }
  function restore(chat, result) {
    const priorY = chat.range.getBoundingClientRect().top;
    const fresh = parseView(result.view);
    updateChildren(document.querySelector(".wrap"), chat.view, fresh);
    chat.view = fresh;
    revision = result.revision;
    for (const data of document.querySelectorAll("figure script[data-wisp-kind]")) {
      const svg = data.closest("figure").querySelector("svg");
      const kind = data.dataset.wispKind;
      if (svg && !svg.dataset.rendered && ["flow","seq"].includes(kind)) window.WIKI[kind](svg.id,JSON.parse(data.textContent));
    }
    const range = document.createRange();
    if (result.figure && document.getElementById(result.figure)) {
      range.selectNode(document.getElementById(result.figure).closest("figure"));
    } else if (result.target) {
      const nodes = new Map();
      const walker = document.createTreeWalker(document.querySelector(".wrap"),NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) nodes.set(marker(walker.currentNode),walker.currentNode);
      const [a,i] = result.target.start, [b,j] = result.target.end;
      range.setStart(nodes.get(a),i);
      range.setEnd(nodes.get(b),j);
    } else {
      CSS.highlights.delete("wisp-target");
      chat.input.disabled = true;
      return;
    }
    window.scrollBy(0,range.getBoundingClientRect().top-priorY);
    highlight(chat,range);
    if (result.entry && parent !== window) parent.postMessage({wiki:"entry",entry:result.entry},location.origin);
  }
  async function submit(chat, undo = false) {
    if (chat.busy || active !== chat) return;
    const command = chat.confirmation?.command || chat.input.value.trim();
    if (!undo && !command) return;
    chat.busy = true;
    chat.undo.disabled = true;
    chat.retry.hidden = true;
    chat.output.textContent = undo ? "Отмена…" : "Codex отвечает…";
    try {
      await chat.opened;
      if (active !== chat) return;
      let result = chat.confirmation || await post({action:undo ? "undo" : "ask",dialog:chat.id,command});
      if (active !== chat) return;
      if (result.request) {
        chat.confirmation = {request:result.request,command};
        result = await post({action:"confirm",dialog:chat.id,request:result.request});
        if (active !== chat) return;
        chat.confirmation = null;
      }
      if (result.view) restore(chat,result);
      const line = document.createElement("div");
      line.textContent = undo ? "Правка отменена." : command+"\n"+result.text;
      chat.log.append(line);
      chat.log.scrollTop = chat.log.scrollHeight;
      chat.output.textContent = "";
      if (!undo && chat.input.value.trim() === command) chat.input.value = "";
      chat.undo.hidden = !result.canUndo;
    } catch (err) {
      if (active !== chat) return;
      if (err.status === 409) chat.confirmation = null;
      if (err.result?.view) restore(chat,err.result);
      chat.output.textContent = (err.result?.quote ? "Сейчас: "+err.result.quote+"\n" : "")+err.message;
      chat.retry.hidden = undo || chat.input.disabled;
    } finally {
      chat.busy = false;
      chat.undo.disabled = Boolean(chat.confirmation);
      if (active === chat) { chat.input.focus({preventScroll:true}); position(); }
    }
  }
  function selected() {
    const sel = getSelection();
    if (dragging || !sel.rangeCount || sel.isCollapsed) return;
    const range = sel.getRangeAt(0).cloneRange();
    if (!range.toString().trim() || active?.panel.contains(range.commonAncestorContainer)) return;
    const target = address(range);
    if (!target) return;
    if (active && JSON.stringify(active.initial) === JSON.stringify(target)) return;
    close();
    const panel = document.createElement("section");
    panel.id = "wisp-chat";
    panel.setAttribute("role","dialog");
    panel.setAttribute("aria-label","Чат по выделению");
    panel.innerHTML = '<div role="log"></div><output aria-live="polite"></output><form><input aria-label="Вопрос или команда для Codex" placeholder="Спросить или изменить…" autocomplete="off"></form><button id="wisp-undo" hidden>Отменить</button><button id="wisp-retry" hidden>Повторить</button>';
    document.body.append(panel);
    const chat = {panel,range,initial:target,input:panel.querySelector("input"),log:panel.querySelector("[role=log]"),
      output:panel.querySelector("output"),undo:panel.querySelector("#wisp-undo"),retry:panel.querySelector("#wisp-retry")};
    active = chat;
    highlight(chat,range);
    chat.input.focus({preventScroll:true});
    function openDialog() {
      return post({action:"open",target}).then(result => {
        chat.id = result.dialog;
        if (active !== chat) return post({action:"close",dialog:chat.id},true);
        chat.view = parseView(result.view);
        if (result.current) {
          restore(chat,result.current);
          chat.output.textContent = result.notice;
        }
      });
    }
    chat.opened = openDialog();
    chat.opened.catch(err => { if (active === chat) chat.output.textContent = err.message; });
    panel.querySelector("form").onsubmit = e => { e.preventDefault(); submit(chat); };
    chat.undo.onclick = () => submit(chat,true);
    chat.retry.onclick = () => { if (!chat.id) chat.opened=openDialog(); submit(chat); };
  }
  document.addEventListener("selectstart",e => {
    if (active && !active.panel.contains(e.target)) close();
  });
  document.addEventListener("pointerdown",e => { dragging = !active?.panel.contains(e.target); });
  document.addEventListener("pointerup",e => {
    dragging = false;
    if (!active?.panel.contains(e.target)) selected();
  });
  document.addEventListener("keyup",e => {
    if (!active?.panel.contains(e.target) && (e.key === "Shift" || (!e.shiftKey && e.key.startsWith("Arrow")))) selected();
  });
  document.addEventListener("keydown",e => {
    if (e.key === "Escape" && active) { e.preventDefault(); close(); getSelection().removeAllRanges(); }
  });
  window.addEventListener("scroll",position,{passive:true});
  window.addEventListener("resize",position);
  window.addEventListener("pagehide",close);
})();
