// Bridge between the GTK host and Codex's renderCard (cards.js). The host owns
// the brain connection: it calls window.cachivacheStage.receive(msg) with
// card / dismiss / rejected messages and gets clicks back through the
// "stage" script message handler. Nothing here reaches the network.
"use strict";
(() => {
  const focus = document.getElementById("focus");
  const rail = document.getElementById("rail");
  const slots = new Map(); // card id -> slot element
  const RAIL_MAX = 8;

  function post(msg) {
    const handler = window.webkit?.messageHandlers?.stage;
    if (handler) handler.postMessage(JSON.stringify(msg));
  }

  function withDismiss(card) {
    const actions = (card.actions || []).filter(a => a.id !== "dismiss");
    return { ...card, actions: [...actions, { id: "dismiss", label: "Dismiss" }] };
  }

  // Keep Tab near the removed card. Never put another action under
  // a held Enter key, even when the next card also offers Dismiss.
  function focusArticle(slot) {
    if (document.activeElement !== document.body) return;
    const article = slot.querySelector("article");
    article.tabIndex = -1;
    article.focus();
  }

  function toFocus(slot) {
    const current = focus.firstElementChild;
    if (current === slot) return;
    // Moving a slot between parents can drop keyboard focus to the body.
    // Restore a surviving control, never one on an evicted card.
    const active = document.activeElement;
    // A notice hides the whole rail. WebKit cannot focus a hidden
    // control, so remember it for expiry while this notice is on top.
    if (slot.querySelector(".cc-notice") && (current?.contains(active) || rail.contains(active))) {
      slot.previousControl = active;
    }
    if (current) rail.prepend(current);
    focus.replaceChildren(slot);
    while (rail.children.length > RAIL_MAX) {
      const old = rail.lastElementChild;
      // No dismiss comes from the brain when only the rail drops a card.
      if (old.pendingPaint) post({ type: "evicted", ...old.pendingPaint });
      slots.delete(old.dataset.slotFor);
      const restore = old.contains(active);
      old.remove();
      if (restore) focusArticle(rail.lastElementChild);
    }
    if (active?.isConnected && active !== document.body && document.activeElement === document.body) {
      active.focus({ preventScroll: slot.productTop != null });
    }
  }

  // The shop swaps priced results into existing rows. Sizes can wrap
  // above the reader, so a pixel offset alone can lose the current item.
  function productAnchor(slot) {
    // A sliver of the previous row can still show its sizes. Follow
    // the first visible product name so that sliver is free to resize.
    const names = slot.querySelectorAll(".cc-product-name");
    for (let index = 0; index < names.length; index++) {
      const { top, bottom } = names[index].getBoundingClientRect();
      if (bottom > 0) return index > 0 && top < innerHeight ? { index, top } : null;
    }
    return null;
  }

  // WebKit can scroll a just-focused article back to its heading. Restore
  // the list only after the last focus change, including manual dismissal.
  function restoreProductPosition(slot) {
    if (slot?.productTop != null) {
      const anchor = slot.productAnchor;
      delete slot.productAnchor;
      const name = anchor && slot.querySelectorAll(".cc-product-name")[anchor.index];
      const top = name ? window.scrollY + name.getBoundingClientRect().top - anchor.top : slot.productTop;
      window.scrollTo(0, Math.round(top));
      delete slot.productTop;
    }
  }

  function card(msg) {
    let slot = slots.get(msg.id);
    if (!slot) {
      slot = document.createElement("div");
      slot.dataset.slotFor = msg.id;
      slots.set(msg.id, slot);
    }
    // A refresh replaces the article. A notice or another request in
    // the same utterance moves it to the rail. Keep each list's position
    // on its own slot so clearing the stage also forgets it.
    const current = focus.firstElementChild;
    if (current?.querySelector(".cc-product")) current.productTop = window.scrollY;
    // A price update can bring a list back from the rail. Measure it
    // before another card changes its width or hides it behind a notice.
    if (current?.productTop > 0) current.productAnchor = productAnchor(current);
    // Restoring focus to a rail control can scroll a new list out of view.
    if (msg.kind === "products") slot.productTop ??= 0;
    const target = renderCard(slot, withDismiss(msg), { deferFocus: slot.parentNode === rail });
    toFocus(slot);
    target?.focus();
    restoreProductPosition(slot);
    // Visibility: sent at once, in order with "empty", because a hidden view
    // may hold animation frames back. "painted" below is for timing only.
    post({ type: "shown" });
    const paint = { card: msg.id, state: msg.state, paint_seq: msg.paint_seq };
    slot.pendingPaint = paint;
    // After the next frame has been produced: close to when it is on screen.
    // Skipped if the card was dismissed meanwhile, so a late "painted" never
    // shows the window after the "empty" that followed it.
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (slots.get(paint.card) === slot && slot.pendingPaint === paint) {
        slot.pendingPaint = null;
        post({ type: "painted", ...paint });
      }
    }));
  }

  function dismiss(id) {
    const slot = slots.get(id);
    if (!slot) return;
    slots.delete(id);
    const wasFocus = slot.parentNode === focus;
    const restore = slot.contains(document.activeElement);
    const neighbour = slot.nextElementSibling ?? slot.previousElementSibling;
    slot.remove();
    if (wasFocus && rail.firstElementChild) toFocus(rail.firstElementChild);
    if (!slots.size) post({ type: "empty" });
    else if (restore) focusArticle(neighbour ?? focus);
    else if (wasFocus && slot.previousControl?.isConnected && slot.querySelector(".cc-notice")
             && document.activeElement === document.body) {
      slot.previousControl.focus({ preventScroll: true });
    }
    if (wasFocus) restoreProductPosition(focus.firstElementChild);
  }

  document.addEventListener("card_action", event => {
    const d = event.detail || {};
    if (typeof d.card === "string" && typeof d.action === "string") {
      post({ type: "card_action", card: d.card, action: d.action });
    }
  });

  window.cachivacheStage = {
    receive(msg) {
      if (!msg || typeof msg !== "object") return;
      if (msg.type === "card") card(msg);
      else if (msg.type === "dismiss") dismiss(msg.id);
      // "rejected": the card stays; the host logs it.
    },
    clear() {
      slots.clear();
      focus.replaceChildren();
      rail.replaceChildren();
    },
  };
  // Without Codex's renderer (cards.js) there is nothing to show: never
  // report loaded, so the host keeps the window hidden.
  if (typeof renderCard === "function") post({ type: "loaded" });
})();
