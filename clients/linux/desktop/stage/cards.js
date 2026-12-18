// Classic script loaded by the stage. Only local artwork may create SVG nodes.
// Text, site names and action labels from a card are always inert.
function renderCard(container, card, { deferFocus = false, beforeNotice } = {}) {
  const { id, kind, title, state, actions = [] } = card;
  const data = card.data ?? {};

  function add(parent, tag, cls, text) {
    const el = document.createElement(tag);
    el.className = cls;
    if (text != null) {
      el.textContent = text;
      el.dir = "auto";
    }
    parent.append(el);
    return el;
  }

  function glyph(parent, name) {
    const paths = {
      tryon: "M8 3a4 4 0 0 0 8 0l6 4-3 5-2-1v10H7V11l-2 1-3-5Z",
      camera: "M3 7h4l2-3h6l2 3h4v13H3Z M12 10a3.5 3.5 0 1 0 .01 0",
      focus: "M3 9V5a2 2 0 0 1 2-2h4m6 0h4a2 2 0 0 1 2 2v4m0 6v4a2 2 0 0 1-2 2h-4m-6 0H5a2 2 0 0 1-2-2v-4 M12 8a4 4 0 1 0 .01 0",
      complete: "m4 12 5 5L20 6",
      answer: "M4 8v8M9 3v18m5-15v12m5-8v4",
      info: "M12 3a9 9 0 1 0 .01 0M12 11v5m0-9v.2",
      products: "M4 8h16l1 13H3L4 8Zm5 3V6a3 3 0 0 1 6 0v5",
      results: "M10 3a7 7 0 1 0 .01 0m5 12 6 6",
      system: "M3 7h4m4 0h10M3 17h10m4 0h4M9 5a2 2 0 1 0 .01 0M15 15a2 2 0 1 0 .01 0",
      undo: "M9 4 3 10l6 6M3 10h11a6 6 0 0 1 6 6v3",
      dismiss: "m6 6 12 12M18 6 6 18",
      arrow: "M3 12h17m-7-7 7 7-7 7",
      sun: "M12 7a5 5 0 1 0 .01 0M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1",
      moon: "M19 16A9 9 0 0 1 9 4a9 9 0 1 0 10 12Z",
      snow: "M12 3v18M4 7l16 10M4 17 20 7M9 4l3 3 3-3M9 20l3-3 3 3",
      cloud: "M7 17a4.5 4.5 0 0 1-.55-8.97A6 6 0 0 1 18 10a3.5 3.5 0 0 1 0 7Z",
      music: "M9 18V5l12-2v13M9 18a3 3 0 1 1-6 0 3 3 0 0 1 6 0Zm12-2a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z",
      rain: "M5 15a4 4 0 0 1 1.4-7.7A6 6 0 0 1 18 9a3.4 3.4 0 0 1 1 6.6M10 14l-2 5m6-4-2 6m5-3-1 2",
    };
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    const path = document.createElementNS(svg.namespaceURI, "path");
    path.setAttribute("d", Object.hasOwn(paths, name) ? paths[name] : paths.info);
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    svg.append(path);
    parent.append(svg);
  }

  function condition(parent, icon) {
    const name = icon === "clear" || icon === "sunny" ? "sun" : icon;
    const symbol = add(parent, "span", "cc-symbol");
    if (["rain", "sun", "snow", "cloud", "moon"].includes(name)) {
      symbol.setAttribute("role", "img");
      symbol.setAttribute("aria-label", name);
      symbol.classList.add("cc-" + name);
      glyph(symbol, name);
    } else {
      add(symbol, "span", "", "–");
    }
  }

  function weather(panel) {
    const row = add(panel, "div", "cc-now");
    const reading = add(row, "div", "");
    const value = add(reading, "strong", "cc-temp", data.now.temp_c + "°");
    add(value, "small", "", "C");
    add(reading, "div", "cc-summary", data.now.summary);
    condition(row, data.now.icon);
    if (!data.hours?.length) return;
    const strip = add(panel, "ol", "cc-hours");
    for (const hour of data.hours) {
      const item = add(strip, "li", "");
      add(item, "span", "cc-muted", hour.t);
      condition(item, hour.icon);
      add(item, "strong", "", hour.temp_c + "°");
    }
  }

  // Only the shutter decides when to advance. Never run a local timer.
  function camera(panel) {
    const row = add(panel, "div", "cc-camera");
    const lens = add(row, "strong", "cc-lens");
    const finished = data.phase === "done";
    const stopped = data.phase === "stopped";
    const counting = data.phase === "countdown" && Number.isSafeInteger(data.countdown) && data.countdown > 0;
    if (counting) {
      lens.textContent = String(data.countdown);
    } else {
      glyph(lens, finished ? "complete" : stopped ? "dismiss" : "focus");
    }
    const copy = add(row, "div", "");
    if (finished || stopped) {
      add(copy, "p", "cc-message", finished ? "Session complete" : "Auto shutter off");
      return;
    }
    add(copy, "p", "cc-message", counting ? "Hold still" : data.hint || data.text);
    if (typeof data.saving === "boolean") {
      add(copy, "p", "cc-mode", data.saving ? "Auto shutter on" : "Dry run · No photos saved");
    }
    // A tick can land between pressing Dismiss and releasing it.
    // Keep the button connected only during the same capture mode.
    if (typeof data.saving === "boolean" && actions.every(action => action.id === "dismiss")) {
      panel.cameraContext = JSON.stringify([id, card.private, data.saving, data.variant, actions]);
      const prior = container.firstElementChild;
      if (prior?.cameraContext === panel.cameraContext) {
        const heading = prior.querySelector("h2");
        const caption = header.querySelector("h2").textContent;
        if (heading.textContent !== caption) heading.textContent = caption;
        prior.querySelector(".cc-camera").replaceWith(row);
        return true;
      }
    }
  }

  // Decode only the brain's bounded JPEGs. Keep the glyph until a
  // successful load, including when the decoder rejects a damaged file.
  function inlineImage(frame, src, side, bytes, baselineOnly = false) {
    if (!isInlineJpeg(src, side, bytes, baselineOnly)) return false;
    const image = new Image();
    image.alt = "";
    image.decoding = kind === "tryon" ? "sync" : "async";
    // Count accepted JPEGs even if decoding fails and the glyph stays.
    frame.setAttribute("data-inline-jpeg", "");
    frame.pendingImage = image;
    image.onerror = () => { delete frame.pendingImage; };
    image.onload = () => {
      delete frame.pendingImage;
      if (image.naturalWidth <= side && image.naturalHeight <= side) frame.replaceChildren(image);
    };
    image.src = src;
    return true;
  }

  function studioNotice(panel) {
    panel.classList.add("cc-notice");
    add(panel, "p", "cc-message", "Try taking the photos again.");
  }

  function studio(panel) {
    const photos = data.photos;
    if (card.private !== true || !Array.isArray(photos) || !photos.length || photos.length > 3) return false;
    const poses = new Map([["front", "Front"], ["side", "Side"], ["back", "Back"]]);
    const strip = document.createElement("div");
    strip.className = "cc-studio";
    for (const photo of photos) {
      if (photo?.unaltered !== true || !poses.has(photo.pose)) return false;
      const view = add(strip, "figure", "");
      const frame = add(view, "div", "cc-portrait");
      glyph(frame, "camera");
      if (!inlineImage(frame, photo.image, 720, 96 * 1024, true)) return false;
      // The header can pass even if the decoder rejects the body. A
      // partial set must not keep its save label or replace a later card.
      frame.pendingImage.onerror = () => {
        delete frame.pendingImage;
        if (strip.parentNode !== panel || panel.parentNode !== container) return;
        beforeNotice?.();
        strip.remove();
        label.remove();
        studioNotice(panel);
        announce();
      };
      add(view, "figcaption", "", poses.get(photo.pose));
      poses.delete(photo.pose);
    }
    panel.append(strip);
    const mode = data.saved === true ? "Saved" : data.dry_run === false ? "Not saved" : "Dry run · Nothing saved";
    const label = add(panel, "p", "cc-muted", mode);
    return true;
  }

  function tryOnNotice(panel) {
    panel.classList.add("cc-notice");
    add(panel, "p", "cc-message", "Try another item.");
  }

  function tryOn(panel) {
    const { provider, generated } = data;
    if (card.private !== true || typeof provider !== "string" || !provider.trim()) return false;
    if (data.sending === true && !("image" in data)) {
      add(panel, "strong", "", data.name || title);
      add(panel, "p", "cc-message cc-disclosure", "Sending your photo and the item picture to " + provider + " for the try-on…");
      return true;
    }
    if (data.sending || data.unaltered !== true || !Number.isFinite(generated)
        || generated < 0 || generated > 1) return false;
    const look = document.createElement("div");
    look.className = "cc-tryon";
    const frame = add(look, "div", "cc-portrait");
    if (!inlineImage(frame, data.image, 1024, 256 * 1024, true)) return false;
    const photo = frame.pendingImage;
    photo.alt = "Your photo with the selected item";
    photo.onerror = () => {
      delete frame.pendingImage;
      if (look.parentNode !== panel || panel.parentNode !== container) return;
      beforeNotice?.();
      look.remove();
      tryOnNotice(panel);
      announce();
    };
    const item = add(look, "div", "cc-item");
    if (data.brand) add(item, "p", "cc-muted", data.brand);
    add(item, "strong", "", data.name || title);
    if (data.price) add(item, "p", "cc-price", data.price);
    const percent = generated.toLocaleString("en-GB", {style: "percent", maximumFractionDigits: 2});
    const credit = add(item, "p", "cc-credit", provider + " generated the clothing");
    add(credit, "span", "", percent + " of the picture");
    panel.append(look);
    return true;
  }

  function nowPlaying(panel) {
    // A late cover must not replace selected credits or the focused button.
    // Compare every other field, including privacy and available actions.
    const { artwork, ...track } = data;
    let old;
    if (state === "ready") {
      panel.trackContent = JSON.stringify([id, title, card.private, actions, track]);
      const prior = container.firstElementChild;
      if (prior?.trackContent === panel.trackContent) {
        old = prior.querySelector(".cc-cover");
        const image = old.pendingImage ?? old.querySelector("img");
        if (artwork && image?.getAttribute("src") === artwork) return true;
      }
    }
    const row = add(panel, "div", "cc-track");
    const cover = add(row, "div", "cc-cover");
    cover.setAttribute("aria-hidden", "true");
    add(cover, "span", "cc-record");
    inlineImage(cover, artwork, 320, 96 * 1024);
    if (old) {
      // A late decode for the previous cover can only touch its detached frame.
      old.replaceWith(cover);
      return true;
    }
    const copy = add(row, "div", "cc-track-copy");
    if (Array.isArray(data.artists) && data.artists.length) {
      add(copy, "strong", "cc-artist", data.artists.join(", "));
    }
    if (data.album) add(copy, "span", "cc-muted", data.album);
    const meta = add(copy, "div", "cc-playback");
    if (data.status) add(meta, "span", "", data.status);
    add(meta, "span", "cc-muted", data.source || "Spotify");
  }

  function references(panel, entries, compact) {
    if (!entries?.length) return;
    const list = add(panel, "ol", compact ? "cc-sources" : "cc-results");
    for (const entry of entries) {
      const item = add(list, "li", "");
      const copy = add(item, "div", "");
      add(copy, "strong", "", entry.title);
      try {
        const url = new URL(entry.url);
        if (["http:", "https:"].includes(url.protocol)) {
          add(copy, "span", "cc-site", url.hostname);
        }
      } catch {
        // The title remains useful even without a valid source URL.
      }
      if (!compact && entry.snippet) add(copy, "p", "cc-muted", entry.snippet);
    }
  }

  // Reuse even a pending JPEG. A different picture needs a fresh
  // frame so a late load cannot overwrite it.
  function productPicture(prior, thumb) {
    const picture = prior?.pendingImage ?? prior?.querySelector("img");
    if (thumb && picture?.getAttribute("src") === thumb) return prior;
    // An empty bag has no outstanding load and can take its first picture.
    let frame = prior;
    if (!frame || frame.hasAttribute("data-inline-jpeg")) {
      frame = document.createElement("div");
      frame.className = "cc-thumb";
      frame.setAttribute("aria-hidden", "true");
      glyph(frame, "products");
    }
    if (thumb) inlineImage(frame, thumb, 240, 16 * 1024);
    return frame;
  }

  function productOffer(row, item) {
    const price = item.price || "Price unavailable";
    if (row.shopPrice !== price) {
      if (row.shopPrice === undefined) add(row, "strong", "cc-price", price);
      else row.querySelector(".cc-price").textContent = price;
      row.shopPrice = price;
    }

    const availability = JSON.stringify([item.in_stock, item.sizes]);
    if (row.shopAvailability === availability) return;
    row.shopAvailability = availability;
    const sizes = Array.isArray(item.sizes) ? item.sizes.filter(size => typeof size === "string") : [];
    const stock = row.querySelector(".cc-stock") ?? add(row, "div", "cc-stock");
    stock.replaceChildren();
    if (item.in_stock === false) {
      add(stock, "span", "cc-muted", "Sold out");
    } else if (sizes.length) {
      add(stock, "span", "cc-muted", "Sizes");
      for (const size of sizes) add(stock, "span", "cc-size", size);
    } else {
      add(stock, "span", "cc-muted", item.in_stock === true ? "In stock" : "Stock unknown");
    }
  }

  // Never load image or url from a shop record. Only thumb may contain pixels.
  function products() {
    const items = Array.isArray(data.items) ? data.items.filter(item => item?.name) : [];
    if (items.length) {
      // Keep selected text in unchanged rows as more shops answer. Dismiss
      // is the only action shared by the pending and ready layouts.
      const heading = header.querySelector("h2").textContent;
      const priorPanel = container.firstElementChild;
      const actionState = actions.every(action => action.id === "dismiss") ? null : state;
      panel.shopContext = JSON.stringify([id, heading, card.private, actions, actionState, data.undoable]);
      const reuse = priorPanel?.shopContext === panel.shopContext;
      if (reuse) panel = priorPanel;
      const list = reuse ? panel.querySelector(".cc-products") : add(panel, "ol", "cc-products");
      if (!reuse) list.setAttribute("aria-label", heading);
      const previousFrames = container.querySelectorAll(".cc-thumb");
      let remaining = 12;
      for (const [index, item] of items.entries()) {
        const thumb = remaining > 0 ? item.thumb : null;
        if (thumb) remaining--;
        const prior = previousFrames[index];
        const frame = productPicture(prior, thumb);
        // A price or stock update can arrive while the shopper copies the name.
        // A different listing with the same name must lose the old selection.
        const content = JSON.stringify([item.brand, item.name, item.url]);
        const old = list.children[index];
        if (old?.shopContent === content) {
          if (frame !== prior) prior.replaceWith(frame);
          productOffer(old, item);
          continue;
        }
        const row = document.createElement("li");
        row.className = "cc-product";
        row.shopContent = content;
        if (old) old.replaceWith(row);
        else list.append(row);
        row.append(frame);
        const details = add(row, "div", "cc-details");
        if (item.brand) add(details, "span", "cc-brand", item.brand);
        // Keep the full name in the DOM even when only two lines fit.
        const name = String(item.name);
        const dot = name.indexOf(" · ");
        const split = dot > 0 && dot + 3 < name.length;
        const label = add(details, "strong", "cc-product-name", split ? name.slice(0, dot) : name);
        label.title = label.textContent;
        if (split) add(details, "span", "cc-muted cc-product-detail", name.slice(dot + 3));
        productOffer(row, item);
      }
      if (reuse) {
        while (list.childElementCount > items.length) list.lastElementChild.remove();
        const busy = String(state === "pending");
        if (panel.getAttribute("aria-busy") !== busy) {
          panel.setAttribute("aria-busy", busy);
          if (state === "pending") add(panel, "p", "cc-searching", "Checking shops…");
          else panel.querySelector(".cc-searching")?.remove();
          requestAnimationFrame(announce);
        }
        return true;
      }
    } else if (state === "ready") {
      add(panel, "p", "cc-muted", data.text || "Nothing found.");
    }
    if (state === "pending") add(panel, "p", "cc-searching", "Checking shops…");
  }

  let panel = document.createElement("article");
  // Keep the reader's selection as the answer grows. A retry can
  // replace the text under the same ID, so only extend an exact prefix.
  if (kind === "answer" && state === "ready" && typeof data.text === "string") {
    const { text, sources, ...rest } = data;
    panel.answerContext = JSON.stringify([id, title, card.private, actions, rest]);
    panel.answerSources = JSON.stringify(sources ?? []);
    const prior = container.firstElementChild;
    if (prior?.answerContext === panel.answerContext && !prior.querySelector(".cc-actions")) {
      const words = prior.querySelector(".cc-message").firstChild;
      if (words && text.startsWith(words.data)) {
        if (text.length > words.length) words.appendData(text.slice(words.length));
        if (prior.answerSources !== panel.answerSources) {
          prior.querySelector(".cc-sources")?.remove();
          references(prior, sources, true);
          prior.answerSources = panel.answerSources;
        }
        return;
      }
    }
  }
  panel.className = "cc-card";
  if (kind === "products") panel.classList.add("cc-shop");
  if (kind === "answer") panel.classList.add("cc-answer");
  if (kind === "info" && data.variant === "now_playing") panel.classList.add("cc-playing");
  if (kind === "status" && state === "error" && data.variant === "notice") panel.classList.add("cc-notice");
  panel.dataset.private = String(card.private === true);
  panel.setAttribute("aria-busy", String(state === "pending"));
  const header = add(panel, "header", "cc-header");
  const symbol = add(header, "span", "cc-badge");
  const working = kind === "status" && state === "pending" && data.variant === "working";
  if (working) {
    // Never use a request title, query or arbitrary label for this public card.
    const [icon, caption] = workingLabel(data.label);
    panel.classList.add("cc-working");
    glyph(symbol, icon);
    add(header, "h2", "", caption);
  } else {
    glyph(symbol, kind === "profile" ? "camera" : data.variant === "now_playing" ? "music" : kind);
    add(header, "h2", "", kind === "tryon" ? "Try-on" : title || data.place || data.query || data.what || "Cachivache");
  }

  let status = container.querySelector(":scope > .cc-status");
  // Products fill in while the shops answer: show what has arrived so far.
  const filling = kind === "products" && data.items?.length > 0;
  if (state === "pending" && !filling) {
    if (!working) {
      const skeleton = add(panel, "div", "cc-loading");
      skeleton.setAttribute("aria-hidden", "true");
    }
  } else if (kind === "tryon") {
    if (state !== "ready" || !tryOn(panel)) tryOnNotice(panel);
  } else if (kind === "profile") {
    if (state !== "ready" || !studio(panel)) studioNotice(panel);
  } else if (state === "error") {
    add(panel, "p", "cc-message", data.text || "Couldn’t load this card. Please try again.");
  } else if (kind === "info" && data.variant === "weather" && data.now) {
    weather(panel);
  } else if (kind === "camera" && ["waiting", "steady", "countdown", "done", "stopped"].includes(data.phase)) {
    if (camera(panel)) return;
  } else if (kind === "info" && data.variant === "now_playing" && data.track) {
    if (nowPlaying(panel)) return;
  } else if (kind === "products") {
    if (products()) return;
  } else if (kind === "results") {
    if (data.items?.length) references(panel, data.items, false);
    else add(panel, "p", "cc-muted", "No results found.");
  } else if (kind === "system" && data.to != null) {
    const change = add(panel, "div", "cc-change");
    if (data.from != null) {
      add(change, "span", "cc-muted", data.from);
      glyph(change, "arrow");
    }
    add(change, "strong", "", data.to);
  } else {
    add(panel, "p", "cc-message", data.text);
    references(panel, data.sources, true);
  }

  let footer;
  for (const action of actions) {
    const dismiss = action.id === "dismiss";
    if (!dismiss && (kind === "tryon" || state !== "ready")) continue;
    if (action.id === "undo" && data.undoable === false) continue;
    if (!dismiss) footer ??= add(panel, "footer", "cc-actions");
    const button = add(dismiss ? header : footer, "button", dismiss ? "cc-close" : "cc-action");
    button.type = "button";
    button.dataset.action = action.id;
    if (dismiss || action.id === "undo") glyph(button, action.id);
    if (dismiss) button.setAttribute("aria-label", action.label || "Dismiss");
    else add(button, "span", "", action.label);
    button.onclick = () => {
      if (!container.contains(button)) return;
      container.dispatchEvent(new CustomEvent("card_action", {
        bubbles: true, detail: { type: "card_action", card: id, action: action.id },
      }));
    };
  }

  if (panel.classList.contains("cc-notice")) beforeNotice?.();
  const focus = document.activeElement;
  const previous = container.firstElementChild;
  const update = previous?.dataset.cardId === id;
  panel.dataset.cardId = id;
  // The live region must survive progressive updates outside aria-busy.
  // Keep private content out of the status, including the card title.
  if (status && previous !== status) {
    previous.replaceWith(panel);
  } else {
    container.replaceChildren(panel);
    status = add(container, "span", "cc-status");
    status.setAttribute("role", "status");
  }
  function announce() {
    if (panel.parentNode !== container) return;
    const failed = state === "error" || panel.classList.contains("cc-notice");
    const message = state === "pending" ? "Loading" : failed ? "Card failed to load" : "Card ready";
    if (status.textContent !== message) status.textContent = message;
  }
  if (!update) status.textContent = "";
  requestAnimationFrame(announce);
  if (update && previous.contains(focus)) {
    const buttons = Array.from(panel.querySelectorAll("button"));
    const match = buttons.find(button => button.dataset.action === focus.dataset.action);
    panel.tabIndex = -1;
    // Reading a list or its card must never transfer focus to an action.
    const reading = previous === focus || focus.classList.contains("cc-products");
    const target = reading ? panel : match ?? panel.querySelector(".cc-close") ?? panel;
    // A move between parents would immediately undo focus set here.
    if (deferFocus) return target;
    target.focus({ preventScroll: true });
  }
}

function workingLabel(label) {
  switch (label) {
    case "searching": return ["results", "Searching…"];
    case "shopping": return ["products", "Finding items…"];
    case "weather": return ["cloud", "Checking the weather…"];
    default: return ["answer", "Working…"];
  }
}

// Limit the compressed payload and the frame dimensions before asking the
// browser to decode it. Accept baseline and progressive JPEGs from the brain.
function isInlineJpeg(value, side, maxBytes, baselineOnly = false) {
  const prefix = "data:image/jpeg;base64,";
  if (typeof value !== "string" || !value.startsWith(prefix)) return false;
  if (value.length > prefix.length + 4 * Math.ceil(maxBytes / 3)) return false;
  const encoded = value.slice(prefix.length);
  if (encoded.length % 4 || !/^[A-Za-z0-9+/]+={0,2}$/.test(encoded)) return false;
  let bytes;
  try {
    bytes = atob(encoded);
  } catch {
    return false;
  }
  const word = i => bytes.charCodeAt(i) * 256 + bytes.charCodeAt(i + 1);
  if (bytes.length > maxBytes || word(0) !== 0xffd8) return false;
  for (let i = 2; i + 4 <= bytes.length;) {
    if (bytes.charCodeAt(i) !== 0xff) return false;
    const marker = bytes.charCodeAt(i + 1);
    const length = word(i + 2);
    if (length < 2 || i + 2 + length > bytes.length) return false;
    if (marker === 0xc0 || (!baselineOnly && marker === 0xc2)) {
      const height = word(i + 5), width = word(i + 7);
      return length >= 8 && height > 0 && height <= side && width > 0 && width <= side;
    }
    // Skip only metadata, quantisation and Huffman tables before the frame.
    if (!(marker >= 0xe0 && marker <= 0xef) && ![0xfe, 0xdb, 0xc4].includes(marker)) return false;
    i += length + 2;
  }
  return false;
}
