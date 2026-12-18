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
  let waitingForRail = false;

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

  // The brain still owns the card and any expiry timer. Retire only
  // the local slot and any paint callback that can no longer complete.
  function evict(slot) {
    if (slot.pendingPaint) post({ type: "evicted", ...slot.pendingPaint });
    slots.delete(slot.dataset.slotFor);
    slot.remove();
  }

  // Only a list sharing the rail scrolls independently. Let Tab
  // reach it for arrow keys and Page Down until it expands again.
  function updateListFocus(active = document.activeElement) {
    for (const list of document.querySelectorAll(".cc-products")) {
      if (rail.contains(list) && rail.children.length > 1) list.tabIndex = 0;
      else {
        // A move between parents can drop focus before tabindex goes away.
        if (list === active) {
          const card = list.closest("article");
          card.tabIndex = -1;
          card.focus({ preventScroll: true });
        }
        list.removeAttribute("tabindex");
      }
    }
  }

  function toFocus(slot) {
    const current = focus.firstElementChild;
    if (current === slot) return;
    // Moving a slot between parents can drop keyboard focus to the body.
    // Restore a surviving control, never one on an evicted card.
    const active = document.activeElement;
    // A notice hides the whole rail. WebKit cannot focus a hidden
    // control, so remember it for expiry while this notice is on top.
    const superseded = current?.querySelector(".cc-notice");
    const notice = slot.querySelector(".cc-notice");
    if (notice) {
      if (superseded) slot.previousControl = current.previousControl;
      else if (current?.contains(active) || rail.contains(active)) slot.previousControl = active;
    }
    // A notice is temporary. Putting it in the rail would resurrect
    // it if the new result were dismissed before the timer fired.
    if (superseded) evict(current);
    else if (current) rail.prepend(current);
    focus.replaceChildren(slot);
    if (superseded && current.contains(active)) focusArticle(slot);
    while (rail.children.length > RAIL_MAX) {
      const old = rail.lastElementChild;
      const restore = old.contains(active);
      evict(old);
      if (restore) focusArticle(rail.lastElementChild);
    }
    updateListFocus(active);
    // The notice hid the focused control. If a refresh replaced it,
    // focus the article so a held key cannot trigger a new action.
    if (superseded && !notice && active === document.body && current.previousControl) {
      if (current.previousControl.isConnected) current.previousControl.focus({ preventScroll: true });
      else focusArticle(slot);
    }
    if (active?.isConnected && active !== document.body && document.activeElement === document.body) {
      active.focus({ preventScroll: slot.readingTop != null });
    }
  }

  // The shop swaps priced results into existing rows. Sizes can wrap
  // above the reader, so a pixel offset alone can lose the current item.
  function productAnchor(slot, clipTop = 0, clipBottom = innerHeight) {
    // A sliver of the previous row can still show its sizes. Follow
    // the first visible product name so that sliver is free to resize.
    const names = slot.querySelectorAll(".cc-product-name");
    for (let index = 0; index < names.length; index++) {
      const { top, bottom } = names[index].getBoundingClientRect();
      if (bottom > clipTop) return index > 0 && top < clipBottom ? { index, top } : null;
    }
    return null;
  }

  // A scrolled rail list has its own viewport. Capture the visible
  // name before a refresh replaces the list or Dismiss expands it.
  function rememberRailProduct(slot) {
    const list = slot?.querySelector(".cc-products");
    if (list?.scrollTop > 0) {
      const { top, bottom } = list.getBoundingClientRect();
      const anchor = productAnchor(slot, Math.max(0, top), Math.min(innerHeight, bottom));
      if (anchor) slot.productAnchor = anchor;
    }
  }

  // WebKit can scroll a just-focused article back to its heading. Restore
  // the reading position after the last focus change, including manual dismissal.
  function restoreReadingPosition(slot) {
    if (slot?.readingTop != null) {
      const anchor = slot.productAnchor;
      delete slot.productAnchor;
      const name = anchor && slot.querySelectorAll(".cc-product-name")[anchor.index];
      const top = name ? window.scrollY + name.getBoundingClientRect().top - anchor.top : slot.readingTop;
      window.scrollTo(0, Math.round(top));
      delete slot.readingTop;
    }
  }

  // The host owns the one-use token. Only report a disclosure if the
  // complete provider line was in the foreground for a paint interval.
  function visibleDisclosure(slot) {
    if (document.hidden || slot.parentNode !== focus) return false;
    const note = slot.querySelector(".cc-disclosure");
    if (!note) return false;
    const r = note.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && r.top >= 0 && r.left >= 0
      && r.bottom <= innerHeight && r.right <= innerWidth;
  }

  function card(msg) {
    let slot = slots.get(msg.id);
    if (!slot) {
      slot = document.createElement("div");
      slot.dataset.slotFor = msg.id;
      slots.set(msg.id, slot);
    }
    // A refresh replaces the article. A notice or another request in
    // the same utterance moves it to the rail. Keep each card's position
    // on its own slot so clearing the stage also forgets it.
    const current = focus.firstElementChild;
    if (current?.querySelector(".cc-product, .cc-answer")) current.readingTop = window.scrollY;
    // A price update can bring a list back from the rail. Measure it
    // before another card changes its width or hides it behind a notice.
    if (current?.readingTop > 0 && current.querySelector(".cc-product")) current.productAnchor = productAnchor(current);
    if (slot.parentNode === rail) rememberRailProduct(slot);
    // Restoring focus to a rail control can scroll a new card out of view.
    if (msg.kind === "products" || msg.kind === "answer") slot.readingTop ??= 0;
    // A refusal can replace Working in place. Rendering the notice
    // hides the rail before toFocus can see which control had focus.
    const active = document.activeElement;
    const target = renderCard(slot, withDismiss(msg), { deferFocus: slot.parentNode === rail });
    // Keep the result where its working caption appeared, even as it fills in.
    if (slot.querySelector(".cc-working")) slot.classList.add("cc-from-working");
    if (current === slot && rail.contains(active) && slot.querySelector(".cc-notice")) {
      slot.previousControl = active;
    }
    toFocus(slot);
    target?.focus();
    restoreReadingPosition(slot);
    // Visibility: sent at once, in order with "empty", because a hidden view
    // may hold animation frames back. This alone never confirms disclosure.
    post({ type: "shown" });
    const paint = { card: msg.id, state: msg.state, paint_seq: msg.paint_seq };
    const pictures = ["products", "profile", "tryon"].includes(msg.kind);
    slot.pendingPaint = paint;
    slot.resumePaint = null;
    requestAnimationFrame(function beforePaint() {
      if (slots.get(paint.card) !== slot || slot.pendingPaint !== paint) return;
      // A speech notice hides the entire rail. Keep the original clock,
      // but don't request more frames while the card cannot paint.
      if (slot.parentNode === rail && focus.querySelector(".cc-notice")) {
        slot.resumePaint = beforePaint;
        waitingForRail = true;
        return;
      }
      // Count loaded images just before this card can first paint. More
      // may load before the acknowledgement. Keep pendingPaint unchanged
      // so an eviction between frames still carries only the update ID.
      const disclosed = msg.kind === "tryon" && msg.data?.sending === true && visibleDisclosure(slot);
      const thumbnails = pictures ? slot.querySelectorAll("[data-inline-jpeg] img").length : 0;
      requestAnimationFrame(() => {
        if (slots.get(paint.card) !== slot || slot.pendingPaint !== paint) return;
        slot.pendingPaint = null;
        if (pictures) {
          paint.thumbnails = thumbnails;
          // If a decoder error removed the studio set between frames,
          // only the first sample describes it. The host accepts that alone.
          const next = slot.querySelectorAll("[data-inline-jpeg] img").length;
          if (next >= thumbnails) {
            paint.thumbnails_next = next;
            paint.thumbnails_expected = slot.querySelectorAll("[data-inline-jpeg]").length;
          }
        }
        if (disclosed && visibleDisclosure(slot)) paint.disclosed = true;
        post({ type: "painted", ...paint });
      });
    });
  }

  function dismiss(id) {
    const slot = slots.get(id);
    if (!slot) return;
    slots.delete(id);
    const wasFocus = slot.parentNode === focus;
    if (wasFocus) rememberRailProduct(rail.firstElementChild);
    const restore = slot.contains(document.activeElement);
    const neighbour = slot.nextElementSibling ?? slot.previousElementSibling;
    slot.remove();
    if (wasFocus && rail.firstElementChild) toFocus(rail.firstElementChild);
    if (!wasFocus) updateListFocus();
    if (!slots.size) post({ type: "empty" });
    else if (restore) focusArticle(neighbour ?? focus);
    else if (wasFocus && slot.previousControl?.isConnected && slot.querySelector(".cc-notice")
             && document.activeElement === document.body) {
      slot.previousControl.focus({ preventScroll: true });
    }
    if (wasFocus) restoreReadingPosition(focus.firstElementChild);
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
      if (waitingForRail && !focus.querySelector(".cc-notice")) {
        waitingForRail = false;
        // Only surviving slots can resume. A refresh has its own callback.
        for (const slot of slots.values()) {
          if (slot.resumePaint) requestAnimationFrame(slot.resumePaint);
          slot.resumePaint = null;
        }
      }
    },
    clear() {
      waitingForRail = false;
      slots.clear();
      focus.replaceChildren();
      rail.replaceChildren();
    },
  };
  // Without Codex's renderer (cards.js) there is nothing to show: never
  // report loaded, so the host keeps the window hidden.
  if (typeof renderCard === "function") post({ type: "loaded" });
})();
