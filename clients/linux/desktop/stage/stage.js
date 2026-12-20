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
  let coveredSelection;

  function post(msg) {
    const handler = window.webkit?.messageHandlers?.stage;
    if (handler) handler.postMessage(JSON.stringify(msg));
  }

  // "shown" also fires in a hidden view. Observe the heading separately
  // so a covered rail or a card below the fold stays unread until seen.
  const headings = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (document.hidden || !entry.isIntersecting || entry.intersectionRatio < 0.5) continue;
      const slot = entry.target.closest("[data-slot-for]");
      if (!slot?.isConnected || slot.heading !== entry.target) continue;
      headings.unobserve(entry.target);
      post({ type: "viewed", ...slot.update });
    }
  }, { threshold: 0.5 });

  function observeHeadings() {
    headings.disconnect();
    if (!document.hidden) {
      for (const slot of slots.values()) if (slot.heading) headings.observe(slot.heading);
    }
  }
  document.addEventListener("visibilitychange", observeHeadings);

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
    // A painted notice can leave before its timer fires. The host still
    // needs to know that this slot no longer keeps the window open.
    post({ type: "evicted", ...slot.update });
    if (coveredSelection?.slot === slot) coveredSelection = null;
    if (slot.heading) headings.unobserve(slot.heading);
    slots.delete(slot.dataset.slotFor);
    slot.remove();
  }

  function scrolledToEnd(viewport) {
    return viewport.scrollTop > 0 && viewport.scrollHeight - viewport.clientHeight - viewport.scrollTop <= 1;
  }

  // With three results, narrow windows scroll the foreground list
  // independently too. Keep Tab in step with the CSS breakpoint.
  const narrow = matchMedia("(max-width: 760px)");
  // By the time the media query changes, WebKit has already expanded
  // the list or collapsed the page. Remember the visible name while
  // scrolling, on the list itself so a new request cannot inherit it.
  document.addEventListener("scroll", event => {
    if (rail.children.length < 2) return;
    const list = focus.querySelector(".cc-products");
    if (!list || list.hasAttribute("tabindex") !== narrow.matches) return;
    if (event.target !== (narrow.matches ? list : document)) return;
    // WebKit can reset the page scroll after CSS switches but before
    // the media query reports the change. Ignore that synthetic position.
    if ((getComputedStyle(list).overflowY === "auto") !== narrow.matches) return;
    // At the bottom, the first visible name on the page can be several
    // rows above the last jacket. Follow the end only for this list length.
    const viewport = narrow.matches ? list : document.scrollingElement;
    list.resizeEndCount = scrolledToEnd(viewport) ? list.childElementCount : 0;
    // Restoring a name also fires scroll. Keep it even if widening
    // exposed a previous row above it, until the reader scrolls again.
    const anchor = list.resizeAnchor;
    const name = anchor && list.querySelectorAll(".cc-product-name")[anchor.index];
    if (name && Math.abs(name.getBoundingClientRect().top - anchor.top) <= 1) return;
    const box = list.getBoundingClientRect();
    list.resizeAnchor = productAnchor(list, Math.max(0, box.top), Math.min(innerHeight, box.bottom));
  }, { capture: true, passive: true });

  narrow.addEventListener("change", () => {
    updateListFocus();
    const list = focus.querySelector(".cc-products");
    if (!list || rail.children.length < 2) return;
    const anchor = list.resizeAnchor;
    const atEnd = list.resizeEndCount === list.childElementCount;
    const name = anchor && list.querySelectorAll(".cc-product-name")[anchor.index];
    if (narrow.matches) {
      if (atEnd || name) window.scrollTo(0, 0);
      if (atEnd) list.scrollTop = list.scrollHeight;
      else if (name) showProduct(list, name, anchor.top);
      else list.scrollTop = 0; // WebKit can retain the previous compact offset.
      if (document.activeElement === list.closest("article")) list.focus({ preventScroll: true });
    } else if (atEnd) {
      window.scrollTo(0, document.documentElement.scrollHeight);
    } else if (name) {
      window.scrollBy(0, Math.round(name.getBoundingClientRect().top - anchor.top));
    }
  });

  function showProduct(list, name, preferredTop) {
    const box = list.getBoundingClientRect();
    const row = name.getBoundingClientRect();
    const top = Math.max(box.top, Math.min(preferredTop, box.bottom - row.height));
    list.scrollTop += row.top - top;
  }

  function updateListFocus(active = document.activeElement) {
    for (const list of document.querySelectorAll(".cc-products")) {
      if (rail.contains(list) || (rail.children.length > 1 && narrow.matches)) list.tabIndex = 0;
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

  // A replacement action must not inherit a held key. Only restore the
  // original control, and leave a new keyboard selection alone.
  function restoreControl(previous, slot) {
    if (!previous || document.activeElement !== document.body) return;
    if (!previous.isConnected) return focusArticle(slot);
    previous.focus({ preventScroll: true });
    // WebKit resets the hidden rail to the top. Reveal a clipped control
    // and its focus ring before paint, without scrolling the whole page.
    if (!narrow.matches && rail.contains(previous) && previous.matches("button, .cc-products")) {
      const control = previous.getBoundingClientRect();
      const bounds = rail.getBoundingClientRect();
      const top = bounds.top + 8, bottom = bounds.bottom - 8; // rail padding
      if (control.top >= top && control.bottom <= bottom) return;
      const card = previous.closest("article").getBoundingClientRect();
      const box = card.height <= bottom - top ? card : control;
      if (box.bottom > bottom) rail.scrollTop += Math.ceil(box.bottom - bottom);
      else if (box.top < top) rail.scrollTop -= Math.ceil(top - box.top);
    }
  }

  // WebKit collapses a selection when its card changes parents.
  function selectionIn(slot) {
    const selection = getSelection();
    if (selection.isCollapsed) return;
    const { anchorNode, anchorOffset, focusNode, focusOffset } = selection;
    if (slot.contains(anchorNode) && slot.contains(focusNode)) {
      return { slot, anchorNode, anchorOffset, focusNode, focusOffset };
    }
    if (selection.getRangeAt(0).intersectsNode(slot)) {
      // A selection spanning cards could grow to include a different result.
      selection.removeAllRanges();
    }
  }

  function restoreSelection(saved) {
    if (!saved || !getSelection().isCollapsed) return;
    const { slot, anchorNode, anchorOffset, focusNode, focusOffset } = saved;
    // A photo decoder can replace content even while the result is hidden.
    if (!slot.querySelector(".cc-notice") && slot.contains(anchorNode) && slot.contains(focusNode)) {
      getSelection().setBaseAndExtent(anchorNode, anchorOffset, focusNode, focusOffset);
      if (saved.railTop != null && slot.parentNode === rail && !narrow.matches) {
        rail.scrollTop += Math.round(selectionTopInRail() - saved.railTop);
      }
    }
  }

  // Focusing Dismiss clears the notice's own selection before the
  // click arrives. Once the reader chooses new words, forget the old ones.
  function forgetIfReselected() {
    if (coveredSelection && !getSelection().isCollapsed) coveredSelection = null;
  }
  document.addEventListener("selectionchange", forgetIfReselected);

  // A notice resets the hidden rail's scroll offset. A result can also
  // move out of the rail on dismissal, so anchor the words, not the list.
  function selectionTopInRail() {
    return getSelection().getRangeAt(0).getBoundingClientRect().top - rail.getBoundingClientRect().top;
  }

  // Hiding the rail leaves a live range in WebKit until the reader
  // focuses Dismiss. Save only a range confined to one surviving card.
  function coverRailSelection() {
    const selection = getSelection();
    if (selection.isCollapsed) return;
    for (const slot of rail.children) {
      const saved = selectionIn(slot);
      if (saved) {
        if (rail.scrollTop > 0) saved.railTop = selectionTopInRail();
        coveredSelection = saved;
        selection.removeAllRanges();
        return;
      }
    }
  }

  function toFocus(slot) {
    const current = focus.firstElementChild;
    const notice = slot.querySelector(".cc-notice");
    // Keep the selection through consecutive notices, but drop it on a new result.
    if (!notice || coveredSelection?.slot === slot) coveredSelection = null;
    if (notice) coverRailSelection();
    if (current === slot) {
      if (narrow.matches && slot.querySelector(".cc-products")) updateListFocus();
      if (slot.previousControl && !notice) {
        restoreControl(slot.previousControl, slot);
        delete slot.previousControl;
      }
      return;
    }
    // Moving a slot between parents can drop keyboard focus to the body.
    // Restore a surviving control, never one on an evicted card.
    const active = document.activeElement;
    // A notice hides the whole rail. WebKit cannot focus a hidden
    // control, so remember it for expiry while this notice is on top.
    const superseded = current?.querySelector(".cc-notice");
    const selected = (current && !superseded && selectionIn(current)) ||
      (slot.parentNode === rail && selectionIn(slot));
    if (notice) {
      if (selected && selected.slot === current) coveredSelection = selected;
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
    // The page stops scrolling when the shop moves to the rail.
    // A notice hides the rail until another result replaces it.
    const earlier = superseded ? rail.firstElementChild : current;
    if (!notice && earlier?.productAnchor && earlier.listTop == null && earlier.railTop == null) {
      const list = earlier.querySelector(".cc-products");
      const anchor = earlier.productAnchor;
      const name = list.querySelectorAll(".cc-product-name")[anchor.index];
      showProduct(list, name, anchor.top);
      earlier.railTop = list.scrollTop;
    }
    if (superseded && !notice && active === document.body) restoreControl(current.previousControl, slot);
    if (active?.isConnected && active !== document.body && document.activeElement === document.body) {
      active.focus({ preventScroll: slot.readingTop != null });
    }
    // Focusing an article also collapses the selection. Restore it last.
    if (!notice) return selected;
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

  // A compact list has its own viewport. Capture the visible
  // name before a refresh replaces the list or Dismiss expands it.
  function rememberShop(slot) {
    const list = slot?.querySelector(".cc-products");
    // Keep the original page position unless the reader scrolled
    // the compact list, including all the way back to the first item.
    if (slot?.railTop != null) {
      const unchanged = list.scrollTop === slot.railTop || !list.getClientRects().length;
      delete slot.railTop;
      if (unchanged) return;
      delete slot.productAnchor;
      slot.readingTop = 0;
    }
    if (list?.scrollTop > 0) {
      const { top, bottom } = list.getBoundingClientRect();
      const anchor = productAnchor(slot, Math.max(0, top), Math.min(innerHeight, bottom));
      if (anchor) slot.productAnchor = { ...anchor, offset: anchor.top - top };
      slot.listTop = list.scrollTop;
      // Late sizes can wrap below the last name. Follow the bottom
      // only while the reader is still looking at the last result.
      slot.endCount = scrolledToEnd(list) ? list.childElementCount : 0;
      slot.readingTop ??= window.scrollY;
    }
  }

  // A full-page list can end at the viewport edge or just above the
  // page padding. Scrolling into an older answer below it is different.
  function shopPageEnd(slot) {
    const list = slot.querySelector(".cc-products:not([tabindex])");
    if (!list) return;
    const bottom = list.getBoundingClientRect().bottom;
    const atEnd = (!narrow.matches || !rail.childElementCount) &&
      window.scrollY + innerHeight >= document.documentElement.scrollHeight - 1;
    if (Math.abs(bottom - innerHeight) <= 1 || atEnd) {
      return { bottom, count: list.childElementCount };
    }
  }

  // WebKit can scroll a just-focused article back to its heading. Restore
  // the reading position after the last focus change, including manual dismissal.
  function restoreReadingPosition(slot, pageEnd) {
    if (slot?.readingTop != null) {
      const anchor = slot.productAnchor;
      delete slot.productAnchor;
      const name = anchor && slot.querySelectorAll(".cc-product-name")[anchor.index];
      const list = slot.querySelector(".cc-products");
      if (pageEnd && list?.childElementCount === pageEnd.count) {
        // Let late sizes wrap upwards. Appending a new product instead
        // keeps the first visible name in place, as it does mid-list.
        window.scrollBy(0, Math.round(list.getBoundingClientRect().bottom - pageEnd.bottom));
      } else if (list && slot.endCount === list.childElementCount) {
        // Older cards can extend the page below the expanded shop.
        if (list.hasAttribute("tabindex")) list.scrollTop = list.scrollHeight;
        else list.scrollIntoView({ block: "end" });
      } else if (list?.hasAttribute("tabindex")) {
        // The list itself can move from the rail to the top of the window.
        const top = list.getBoundingClientRect().top + (anchor?.offset ?? 0);
        list.scrollTop = name ? list.scrollTop + name.getBoundingClientRect().top - top : slot.listTop ?? 0;
      } else {
        const top = name ? window.scrollY + name.getBoundingClientRect().top - anchor.top : slot.readingTop;
        window.scrollTo(0, Math.round(top));
      }
      if (name) name.closest(".cc-products").resizeAnchor = anchor;
      delete slot.endCount;
      delete slot.listTop;
      delete slot.readingTop;
    }
  }

  // The host owns the one-use token. Only report a disclosure if the
  // provider line or camera instructions fit in the foreground across a paint.
  function visibleDisclosure(slot, selector) {
    if (document.hidden || slot.parentNode !== focus) return false;
    const note = slot.querySelector(selector);
    if (!note) return false;
    const r = note.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && r.top >= 0 && r.left >= 0
      && r.bottom <= innerHeight && r.right <= innerWidth;
  }

  function card(msg, waitForMap) {
    const received = performance.now();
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
    // On narrow screens earlier cards share the page scroll. The reader
    // can be far down an answer even when the foreground card is short.
    const switching = narrow.matches && current && current !== slot;
    if (switching || current?.querySelector(".cc-product, .cc-answer")) current.readingTop = window.scrollY;
    // A price update can bring a list back from the rail. Measure it
    // before another card changes its width or hides it behind a notice.
    if (current?.readingTop > 0 && current.querySelector(".cc-product")) current.productAnchor = productAnchor(current);
    const pageEnd = current === slot && msg.kind === "products" && slot.readingTop > 0
      ? shopPageEnd(slot) : null;
    if (narrow.matches) rememberShop(current);
    if (slot.parentNode === rail) rememberShop(slot);
    // Working can become a result under the same ID while the reader
    // is scrolled down to an earlier card. Reveal the result once.
    const replacingWorking = narrow.matches && current === slot && msg.kind !== "status" && slot.querySelector(".cc-working");
    // Restoring focus to a rail control can scroll a new card out of view.
    if (msg.kind === "products" || msg.kind === "answer") slot.readingTop ??= 0;
    else if (switching || replacingWorking) slot.readingTop = 0;
    // A refusal can replace Working in place. Rendering the notice
    // hides the rail before toFocus can see which control had focus.
    const active = document.activeElement;
    const reading = active?.matches(".cc-products") && slot.contains(active);
    // A refresh can replace selected notice text before selectionchange.
    forgetIfReselected();
    const target = renderCard(slot, withDismiss(msg), {
      deferFocus: reading || slot.parentNode === rail,
      // In-place replacements and delayed photo errors hide the rail
      // before toFocus can read its selection or focused control.
      beforeNotice() {
        if (slot.parentNode !== focus) return;
        coverRailSelection();
        if (rail.contains(document.activeElement)) slot.previousControl = document.activeElement;
      },
    });
    // Working can be skipped. Keep the position set by the loading
    // placeholder, camera or provider notice when the result arrives.
    if (slot.querySelector(".cc-working, .cc-loading, .cc-camera, .cc-disclosure")) {
      slot.classList.add("cc-from-working");
    }
    const selected = toFocus(slot);
    const list = reading && slot.querySelector(".cc-products[tabindex]");
    if (list) list.focus({ preventScroll: true });
    else target?.focus();
    restoreSelection(selected);
    restoreReadingPosition(slot, pageEnd);
    // Visibility: sent at once, in order with "empty", because a hidden view
    // may hold animation frames back. This alone never confirms disclosure.
    const update = { card: msg.id, state: msg.state, paint_seq: msg.paint_seq };
    post({ type: "shown", ...update });
    const pictures = ["products", "profile", "tryon"].includes(msg.kind);
    slot.update = update;
    if (slot.heading) headings.unobserve(slot.heading);
    // A loading skeleton cannot stand in for the eventual answer.
    slot.heading = msg.track_view && !slot.querySelector(".cc-loading") ? slot.querySelector(".cc-header") : null;
    if (slot.heading && !document.hidden) headings.observe(slot.heading);
    slot.resumePaint = null;
    // "shown" above can request a window. Wait only for the native map
    // before sampling a disclosure, never before rendering the card.
    slot.noticePaint = waitForMap ? beforePaint : null;
    slot.sizedPaint = null;
    if (!waitForMap) requestAnimationFrame(beforePaint);
    function beforePaint(firstFrame) {
      if (slots.get(update.card) !== slot || slot.update !== update) return;
      // A speech notice hides the entire rail. Keep the original clock,
      // but don't request more frames while the card cannot paint.
      if (slot.parentNode === rail && focus.querySelector(".cc-notice")) {
        slot.resumePaint = beforePaint;
        waitingForRail = true;
        return;
      }
      const firstUs = Math.round((performance.now() - received) * 1000);
      // Count loaded images just before this card can first paint. More
      // may load before the acknowledgement.
      const selector = msg.kind === "tryon" && msg.data?.sending === true ? ".cc-disclosure"
        : msg.kind === "camera" && msg.data?.phase === "waiting" && msg.data?.saving === false ? ".cc-camera"
        : null;
      const disclosed = selector && visibleDisclosure(slot, selector);
      const thumbnails = pictures ? slot.querySelectorAll("[data-inline-jpeg] img").length : 0;
      requestAnimationFrame(nextFrame => {
        if (slots.get(update.card) !== slot || slot.update !== update) return;
        // Keep timing, thumbnails and disclosure out of later evictions.
        const paint = { ...update };
        // The callback timestamps share a timeline. They describe WebKit
        // scheduling, not when the compositor showed the pixels. Omit a
        // stale sample after a long suspension without losing the paint.
        const gapUs = Math.round((nextFrame - firstFrame) * 1000);
        if (firstUs >= 0 && firstUs <= 60000000 && gapUs >= 0 && gapUs <= 60000000) {
          paint.first_us = firstUs;
          paint.gap_us = gapUs;
        }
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
        if (disclosed && visibleDisclosure(slot, selector)) paint.disclosed = true;
        post({ type: "painted", ...paint });
      });
    }
  }

  function dismiss(id) {
    const slot = slots.get(id);
    if (!slot) return;
    if (slot.heading) headings.unobserve(slot.heading);
    slots.delete(id);
    const wasFocus = slot.parentNode === focus;
    const expanding = !wasFocus && rail.children.length === 2 && narrow.matches;
    if (expanding) rememberShop(focus.firstElementChild);
    const next = wasFocus && rail.firstElementChild;
    if (next) rememberShop(next);
    // Check before removing the notice: the reader may have selected it instead.
    const saved = wasFocus && getSelection().isCollapsed && coveredSelection;
    if (wasFocus || coveredSelection?.slot === slot) coveredSelection = null;
    const restore = slot.contains(document.activeElement);
    const neighbour = slot.nextElementSibling ?? slot.previousElementSibling;
    slot.remove();
    const selected = next && toFocus(next);
    if (!wasFocus) updateListFocus();
    if (!slots.size) post({ type: "empty" });
    else if (restore) focusArticle(neighbour ?? focus);
    else if (wasFocus && slot.previousControl && slot.querySelector(".cc-notice")) {
      restoreControl(slot.previousControl, focus);
    }
    restoreSelection(selected || saved);
    if (wasFocus || expanding) restoreReadingPosition(focus.firstElementChild);
  }

  document.addEventListener("card_action", event => {
    const d = event.detail || {};
    const slot = slots.get(d.card);
    if (slot?.update && event.target === slot && typeof d.action === "string") {
      post({ type: "card_action", card: d.card, action: d.action, paint_seq: slot.update.paint_seq });
    }
  });

  // A newly mapped WebView can still have a zero-sized viewport.
  // Wait for layout without polling or retrying a clipped notice.
  window.addEventListener("resize", () => {
    const slot = focus.firstElementChild;
    if (!slot?.sizedPaint || !innerWidth || !innerHeight) return;
    requestAnimationFrame(slot.sizedPaint);
    slot.sizedPaint = null;
  });

  window.cachivacheStage = {
    observeHeadings,
    startNoticePaint(seq) {
      const slot = focus.firstElementChild;
      if (!slot?.noticePaint || slot.update.paint_seq !== seq) return;
      if (innerWidth && innerHeight) requestAnimationFrame(slot.noticePaint);
      else slot.sizedPaint = slot.noticePaint;
      slot.noticePaint = null;
    },
    receive(msg, waitForMap = false) {
      if (!msg || typeof msg !== "object") return;
      if (msg.type === "card") card(msg, waitForMap);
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
      coveredSelection = null;
      headings.disconnect();
      slots.clear();
      focus.replaceChildren();
      rail.replaceChildren();
    },
  };
  // Without Codex's renderer (cards.js) there is nothing to show: never
  // report loaded, so the host keeps the window hidden.
  if (typeof renderCard === "function") post({ type: "loaded" });
})();
