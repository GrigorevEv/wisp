(async () => {
  "use strict";
  const script = document.currentScript;
  let revision = script.dataset.revision;
  let active = null;
  let pending = null;
  let host = window;
  try {
    if (parent !== window && parent.document.getElementById("view") === frameElement && parent.wispPanels)
      host = parent;
  } catch { /* Заметка встроена в стороннюю страницу. */ }
  if (host === window) {
    const css = document.createElement("link");
    css.rel = "stylesheet";
    css.href = "/wisp-panels.css";
    document.head.append(css);
    await import("/wisp-panels.js");
  }
  const dock = host.wispPanels;
  const ui = host.document;
  const content = ui.getElementById("agent-content"), empty = ui.getElementById("agent-empty");
  const style = document.createElement("style");
  style.textContent = "::highlight(wisp-target){background:#f6d878;color:#221b0b}";
  document.head.append(style);
  const endpoint = "/chat" + location.pathname;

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
    empty.hidden = false;
    CSS.highlights.delete("wisp-target");
    if (chat.id) post({action:"close", dialog:chat.id}, true).catch(() => {});
  }
  function marker(node) {
    const prev = node?.previousSibling;
    const m = prev?.nodeType === Node.COMMENT_NODE && /^wisp-text:(\d+)$/.exec(prev.data);
    return m ? Number(m[1]) : null;
  }
  // На концах выделения браузер может захватить отступы между блоками.
  function sameWidgetEdge(range, whole, start) {
    const order = range.compareBoundaryPoints(start ? Range.START_TO_START : Range.END_TO_END,whole);
    if (!order) return true;
    const [left,right] = order < 0 ? [range,whole] : [whole,range];
    const gap = document.createRange();
    const node = start ? "startContainer" : "endContainer", offset = start ? "startOffset" : "endOffset";
    gap.setStart(left[node],left[offset]);
    gap.setEnd(right[node],right[offset]);
    const part = gap.cloneContents();
    for (const el of part.querySelectorAll("script,style,template,[hidden],input[type=hidden]")) el.remove();
    return !part.textContent.trim() && !part.querySelector("button,input,select,textarea,img,svg");
  }
  function address(range) {
    const root = document.querySelector(".wrap");
    if (!root?.contains(range.commonAncestorContainer)) return null;
    for (const widget of root.querySelectorAll("[data-wisp-widget]")) {
      if (!range.intersectsNode(widget)) continue;
      const whole = document.createRange();
      whole.selectNodeContents(widget);
      if (sameWidgetEdge(range,whole,true) && sameWidgetEdge(range,whole,false))
        return {widget:Number(widget.dataset.wispWidget), revision};
    }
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
  function highlight(chat, range) {
    chat.range = range;
    CSS.highlights.set("wisp-target",new Highlight(range));
  }
  function parseView(markup) {
    return new DOMParser().parseFromString(markup,"text/html").querySelector(".wrap");
  }
  function sameKind(a,b) {
    return a && b && a.nodeType === b.nodeType && a.nodeName === b.nodeName &&
      (a.nodeType !== 1 || a.id === b.id);
  }
  // Сопоставляем авторские узлы с живыми. Движок схем добавляет в DOM свои элементы.
  function updateChildren(live, before, after, restored) {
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
      if (fresh === restored?.fresh) {
        const {node,original} = restored;
        node.dataset.wispWidget = fresh.dataset.wispWidget;
        updateChildren(node,original,fresh);
        live.insertBefore(node,pair?.node || null);
        continue;
      }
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
      updateChildren(node,pair.old,fresh,restored);
    }
    while (i < pairs.length) pairs[i++].node?.remove();
  }
  function restore(chat, result, undo = false) {
    const priorY = chat.range.getBoundingClientRect().top;
    const fresh = parseView(result.view);
    const selector = pos => '[data-wisp-widget="'+pos+'"]';
    if (result.replacedWidget && chat.widget) {
      const original = chat.view.querySelector(selector(chat.widget.dataset.wispWidget));
      chat.removed = {node:chat.widget, original};
      original.remove();
      chat.widget.remove();
    }
    const restored = undo && chat.removed && result.widget != null
      ? {...chat.removed, fresh:fresh.querySelector(selector(result.widget))} : null;
    if (revision !== result.revision) updateChildren(document.querySelector(".wrap"), chat.view, fresh, restored);
    if (restored) chat.removed = null;
    chat.widget = result.widget == null ? null : document.querySelector(selector(result.widget));
    chat.view = fresh;
    revision = result.revision;
    for (const data of document.querySelectorAll("figure script[data-wisp-kind]")) {
      const svg = data.closest("figure").querySelector("svg");
      const kind = data.dataset.wispKind;
      if (svg && !svg.dataset.rendered && ["flow","seq"].includes(kind)) window.WIKI[kind](svg.id,JSON.parse(data.textContent));
    }
    if (result.entry && parent !== window) parent.postMessage({wiki:"entry",entry:result.entry},location.origin);
    const range = document.createRange();
    if (chat.widget) {
      range.selectNodeContents(chat.widget);
    } else if (result.figure && document.getElementById(result.figure)) {
      range.selectNode(document.getElementById(result.figure).closest("figure"));
    } else if (result.fragment) {
      const walker = document.createTreeWalker(document.querySelector(".wrap"),NodeFilter.SHOW_COMMENT);
      while (walker.nextNode()) {
        const node = walker.currentNode;
        if (node.data === "wisp-fragment-start") range.setStartAfter(node);
        if (node.data === "wisp-fragment-end") { range.setEndBefore(node); break; }
      }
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
    // Фоновая правка не должна возвращать читателя к прежнему фрагменту.
    if (dock.open && priorY >= 0 && priorY < innerHeight)
      window.scrollBy(0,range.getBoundingClientRect().top-priorY);
    highlight(chat,range);
    chat.input.disabled = false;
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
      if (result.view) restore(chat,result,undo);
      const line = ui.createElement("div");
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
    }
  }
  function start({range,target}) {
    close();
    pending = null;
    const panel = ui.createElement("section");
    panel.id = "wisp-chat";
    panel.setAttribute("aria-label","Чат по выделению");
    panel.innerHTML = `
      <div role="log"></div><output aria-live="polite"></output>
      <form><input aria-label="Вопрос или команда для Codex" placeholder="Спросить или изменить…" autocomplete="off"></form>
      <button id="wisp-undo" hidden>Отменить</button>
      <button id="wisp-retry" hidden>Повторить</button>
      <button id="wisp-discuss" hidden>Обсудить новое выделение</button>`;
    content.append(panel);
    empty.hidden = true;
    const chat = {panel,range,input:panel.querySelector("input"),log:panel.querySelector("[role=log]"),
      output:panel.querySelector("output"),undo:panel.querySelector("#wisp-undo"),retry:panel.querySelector("#wisp-retry"),
      discuss:panel.querySelector("#wisp-discuss")};
    chat.widget = target.widget == null ? null : document.querySelector('[data-wisp-widget="'+target.widget+'"]');
    active = chat;
    highlight(chat,range);
    chat.input.focus({preventScroll:true});
    chat.discuss.onclick = () => { if (pending) start(pending); };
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
  function selected() {
    const sel = getSelection();
    if (!sel.rangeCount || sel.isCollapsed) return;
    const range = sel.getRangeAt(0).cloneRange();
    if (!range.toString().trim()) return;
    const target = address(range);
    if (!target) return;
    if (active && range.compareBoundaryPoints(Range.START_TO_START,active.range) === 0 &&
        range.compareBoundaryPoints(Range.END_TO_END,active.range) === 0) {
      pending = null;
      active.discuss.hidden = true;
      return;
    }
    const fragment = {range,target};
    if (dock.open) start(fragment);
    else {
      pending = fragment;
      if (active) active.discuss.hidden = false;
    }
  }
  function reset() {
    close();
    pending = null;
    getSelection().removeAllRanges();
  }
  function escape(e) {
    if (e.key === "Escape" && (active || pending)) {
      e.preventDefault();
      reset();
    }
  }
  function attach() {
    const events = new AbortController();
    const options = {signal:events.signal};
    document.addEventListener("pointerup", e => {
      if (e.button === 0 && e.target.closest?.(".wrap")) selected();
    },options);
    document.addEventListener("keyup", e => {
      if (e.target.closest?.("#agent, .ix-divider, .top")) return;
      if (e.key === "Shift" || (!e.shiftKey && e.key.startsWith("Arrow"))) selected();
    },options);
    document.addEventListener("copy",() => { if (!dock.open) selected(); },options);
    document.addEventListener("keydown",escape,options);
    if (host !== window) ui.addEventListener("keydown",escape,options);
    dock.connect({
      detach() { events.abort(); reset(); },
      reveal() {
        if (!active && pending) start(pending);
        else if (active) {
          active.log.scrollTop = active.log.scrollHeight;
          active.input.focus({preventScroll:true});
        }
      }
    });
    window.addEventListener("pagehide",() => dock.disconnect(),options);
  }
  attach();
  window.addEventListener("pageshow",e => { if (e.persisted) attach(); });
})();
