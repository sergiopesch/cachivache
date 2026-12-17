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

  function toFocus(slot) {
    const current = focus.firstElementChild;
    if (current === slot) return;
    // Moving a slot between parents can drop keyboard focus to the body.
    // Restore a surviving control, never one on an evicted card.
    const active = document.activeElement;
    if (current) rail.prepend(current);
    focus.replaceChildren(slot);
    while (rail.children.length > RAIL_MAX) {
      const old = rail.lastElementChild;
      // No dismiss comes from the brain when only the rail drops a card.
      if (old.pendingPaint) post({ type: "evicted", ...old.pendingPaint });
      slots.delete(old.dataset.slotFor);
      old.remove();
    }
    if (active?.isConnected && active !== document.body && document.activeElement === document.body) {
      active.focus();
    }
  }

  // WebKit can scroll a just-focused article back to its heading. Restore
  // the list only after the last focus change, including manual dismissal.
  function restoreProductPosition(slot) {
    if (slot?.productTop) {
      window.scrollTo(0, slot.productTop);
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
    // WebKit resets the viewport when the article is replaced. Keep the
    // reader's place as more products arrive on the same foreground card.
    if (msg.kind === "products" && slot.parentNode === focus) slot.productTop = window.scrollY;
    const target = renderCard(slot, withDismiss(msg), { deferFocus: slot.parentNode === rail });
    // A temporary notice moves the list into the rail. Keep the offset
    // on that slot alone so clearing the stage also forgets it.
    const current = focus.firstElementChild;
    if (msg.data?.variant === "notice" && current?.querySelector(".cc-product")) {
      current.productTop = window.scrollY;
    }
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
    else if (restore && document.activeElement === document.body) {
      // Keep Tab near the removed card. Never put another action under
      // a held Enter key, even when the next card also offers Dismiss.
      const article = (neighbour ?? focus).querySelector("article");
      article.tabIndex = -1;
      article.focus();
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
