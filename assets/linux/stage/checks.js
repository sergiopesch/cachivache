// Run on the offline fixture page only.
function checkCards() {
  function check(ok, message) {
    if (!ok) throw new Error(message);
  }
  const slot = slots[1];
  const cameraSlot = document.createElement("div");
  slot.after(cameraSlot);
  const pose = cameraSamples[1];
  function showPose(data) {
    renderCard(cameraSlot, { ...pose, data: { ...pose.data, ...data } });
    check(cameraSlot.firstChild.dataset.private === "true", "private pose");
    check(!cameraSlot.querySelector("img,video,button"), "unexpected camera media or action");
    check(cameraSlot.firstChild.scrollWidth <= cameraSlot.clientWidth + 1, "camera overflow");
  }
  showPose({});
  check(cameraSlot.querySelector(".cc-lens").textContent === "2", "shutter count");
  showPose({ phase: "waiting", saving: false, hint: "<img src=x>" });
  check(cameraSlot.textContent.includes("<img src=x>") && cameraSlot.textContent.includes("Dry run"),
    "inert dry-run hint");
  showPose({ phase: "stopped", saving: false });
  check(cameraSlot.querySelector(".cc-lens").textContent === "" &&
    !cameraSlot.textContent.includes("Auto shutter on"), "stale countdown");
  cameraSlot.remove();
  const shop = document.createElement("div");
  slot.after(shop);
  const item = { ...jackets[0], name: "<img src=x>", price: "", sizes: ["XS", "M"] };
  renderCard(shop, { ...productSample, state: "pending", data: { items: [item] } });
  check(shop.firstChild.ariaBusy === "true" && shop.querySelector(".cc-searching"), "partial results");
  check(!shop.querySelector("a,img,video") && shop.textContent.includes(item.name), "active product content");
  check(shop.textContent.includes("Price unavailable") && shop.querySelectorAll(".cc-size").length === 2,
    "product details");
  shop.querySelector(".cc-close").focus();
  renderCard(shop, productSample);
  check(document.activeElement === shop.querySelector(".cc-close"), "lost product dismiss focus");
  check(!shop.querySelector(".cc-searching") && shop.firstChild.ariaBusy === "false", "stale progress");
  check(shop.querySelectorAll(".cc-product").length === 3 && shop.textContent.includes("Sold out") &&
    shop.textContent.includes("Stock unknown") && !shop.textContent.includes(item.name), "wrong stock");
  check(shop.firstChild.scrollWidth <= shop.clientWidth + 1, "product overflow");
  renderCard(shop, { ...productSample, data: { items: [] } });
  check(!shop.querySelector(".cc-product") && shop.textContent.includes("Nothing found"), "stale products");
  shop.remove();
  const glass = matchMedia("(prefers-contrast: no-preference)").matches &&
    !matchMedia("(prefers-reduced-transparency: reduce)").matches;
  const surface = getComputedStyle(slot.querySelector(".cc-card"));
  check((surface.backgroundImage !== "none") === glass, "unexpected card surface");
  document.documentElement.classList.add("cc-high-contrast");
  check(surface.backgroundImage === "none", "GNOME high contrast needs a solid card");
  document.documentElement.classList.remove("cc-high-contrast");
  check((surface.backgroundImage !== "none") === glass, "contrast change stuck");
  const statusSlot = document.createElement("div");
  slot.after(statusSlot);
  renderCard(statusSlot, { ...samples[2], kind: "status", id: "demo-status", private: true,
    title: "Listening", data: { text: "Ready for your next request." } });
  check(statusSlot.querySelector(".cc-card[data-private=true] .cc-message")?.textContent ===
    "Ready for your next request.", "private status");
  statusSlot.remove();
  const example = document.createElement("div");
  slot.after(example);
  example.className = "demo-wardrobe";
  for (const sample of wardrobe) {
    previewWardrobe(example, sample);
    const panel = example.firstElementChild;
    check(panel.dataset.private === "true" && panel.querySelector(".cc-close"), sample.kind + " privacy");
    check(!panel.querySelector("img, video, a, canvas"), sample.kind + " active media");
    check(panel.scrollWidth <= panel.clientWidth + 1, sample.kind + " overflow");
    check(panel.querySelectorAll("dt").length === (sample.rows?.length || 0), sample.kind + " details");
    const buttons = panel.querySelectorAll(".cc-action");
    check(buttons.length === (sample.choices?.length || 0), sample.kind + " choices");
    if (sample.kind === "confirm") check(buttons[0].textContent === "Keep profile", "destructive default");
  }
  example.remove();
  const system = samples[1];
  const events = [];
  slot.parentNode.addEventListener("card_action", e => events.push(e.detail), { once: true });
  const status = slot.querySelector("[role=status]");
  const undo = slot.querySelector(".cc-action");
  undo.focus();
  renderCard(slot, { ...system, data: { ...system.data, to: "50%" } });
  check(document.activeElement === slot.querySelector(".cc-action"), "lost Undo focus");
  check(slot.textContent.includes("50%") && !slot.textContent.includes("30%"), "stale value");
  undo.click();
  check(!events.length, "detached action");
  document.activeElement.click();
  check(events[0]?.type === "card_action" && events[0].card === system.id &&
    events[0].action === "undo", "wrong action envelope");
  renderCard(slot, { ...system, data: { ...system.data, undoable: false } });
  check(!slot.querySelector(".cc-action"), "offered invalid undo");
  check(document.activeElement === slot.querySelector(".cc-close"), "lost focus when Undo disappeared");
  renderCard(slot, { ...system, actions: [] });
  check(document.activeElement === slot.firstChild, "lost focus when all actions disappeared");
  for (const state of ["pending", "error"]) {
    renderCard(slot, { ...system, state, data: null });
    check(!slot.querySelector(".cc-action") && slot.querySelector(".cc-close"), "state actions");
    check(document.activeElement === slot.firstChild, "card focus jumped to a button");
    check(status && status === slot.querySelector(":scope > [role=status]"), "lost status region");
    check(slot.firstChild.ariaBusy === String(state === "pending"), "busy state");
  }
  // A v1 system card may offer Undo without a separate data flag.
  renderCard(slot, { ...system, data: { text: "Volume set to 30%" } });
  check(slot.querySelector(".cc-action")?.dataset.action === "undo", "lost offered Undo");
  renderCard(slot, musicSample);
  check(slot.firstChild.dataset.private === "true" && slot.textContent.includes("Ada Lake"),
    "private track");
  slot.querySelector(".cc-close").focus();
  const remote = "https://art.example/cover.jpg";
  const jpeg = "data:image/jpeg;base64,";
  const thumb = sampleCover(240);
  check(isInlineJpeg(thumb, 240, 16384), "rejected thumbnail at 240 px");
  check(!isInlineJpeg(sampleCover(241), 240, 16384), "accepted oversized thumbnail before decode");
  // These two payloads have the same encoded length because of base64 padding.
  const padded = atob(thumb.slice(jpeg.length)).padEnd(16384, "x");
  check(isInlineJpeg(jpeg + btoa(padded), 240, 16384), "rejected thumbnail at 16 KiB");
  check(!isInlineJpeg(jpeg + btoa(padded + "x"), 240, 16384), "accepted extra thumbnail byte");
  check(isInlineJpeg(musicSample.data.artwork, 320, 96 * 1024), "rejected local cover");
  for (const artwork of [remote, null, jpeg + "????", jpeg + "AAAA", sampleCover(321),
    musicSample.data.artwork + "A".repeat(128 * 1024)]) {
    check(!isInlineJpeg(artwork, 320, 96 * 1024), "accepted invalid artwork");
    renderCard(slot, { ...musicSample, data: { ...musicSample.data, artwork,
      art_url: remote, url: remote, artists: ["<img>"], status: "Paused" } });
    check(slot.querySelector(".cc-record") && !slot.querySelector("img,a") &&
      slot.textContent.includes("<img>") && slot.textContent.includes("Paused"), "record fallback");
    check(document.activeElement === slot.querySelector(".cc-close"), "lost music dismissal");
  }
  renderCard(slot, { ...musicSample, title: "Nothing playing",
    data: { variant: "now_playing", text: "Spotify is not playing anything right now." } });
  check(!slot.querySelector(".cc-track") && !slot.textContent.includes("Tide") &&
    slot.textContent.includes("right now"), "stale track");

  const title = "<img src=x onerror=alert(1)>";
  const source = new URL("https://weather.example/private?key=private");
  source.username = "demo";
  source.password = "secret";
  const url = source.href;
  const items = [{ title, url, thumb: url }, { title, url: "javascript:alert(1)" }];
  renderCard(slot, { ...samples[3], private: true, data: { items } });
  check(slot.firstChild.dataset.private === "true", "private marker");
  check(!slot.querySelector("a,img,script") && slot.textContent.includes(title), "active markup");
  check(slot.textContent.includes("weather.example") && !/secret|private|javascript/.test(slot.textContent),
    "source metadata");
  renderCard(slot, system);
  check(!slot.textContent.includes(title) && slot.firstChild.dataset.private === "false", "stale result");
  check(document.documentElement.scrollWidth <= innerWidth, "horizontal overflow");
  return "Passed";
}

async function measureCards() {
  // A second animation frame is a conservative proxy for a paint opportunity,
  // not a measurement of display presentation or the voice pipeline.
  const frame = () => new Promise(resolve => requestAnimationFrame(resolve));
  const results = [];
  const slot = slots[0];
  let interrupted = document.hidden;
  const interrupt = () => { interrupted = true; };
  document.addEventListener("visibilitychange", interrupt);
  try {
    await document.fonts.ready;
    for (const card of [...samples, cameraSamples[1], musicSample, productSample]) {
      const times = [];
      for (let i = 0; i < 35; i++) {
        renderCard(slot, { ...card, state: "pending", data: {} });
        await frame();
        await frame();
        if (interrupted || document.hidden) throw new Error("Keep the preview visible");
        const start = performance.now();
        renderCard(slot, card);
        await frame();
        await frame();
        const elapsed = performance.now() - start;
        const rect = slot.getBoundingClientRect();
        if (interrupted || document.hidden || rect.top < 0 || rect.left < 0 || rect.bottom > innerHeight || rect.right > innerWidth) {
          throw new Error("Keep the full first card visible and enlarge the preview");
        }
        if (i >= 5) times.push(elapsed);
      }
      times.sort((a, b) => a - b);
      results.push({ kind: card.data.variant === "now_playing" ? "now_playing" : card.kind, n: times.length,
        median: (times[14] + times[15]) / 2, p95: times[28] });
    }
  } finally {
    document.removeEventListener("visibilitychange", interrupt);
    renderCard(slot, samples[0]);
  }
  return results;
}

async function runChecks() {
  const output = document.createElement("pre");
  document.body.append(output);
  try {
    const result = checkCards();
    const slot = slots[0];
    renderCard(slot, musicSample);
    const until = performance.now() + 2000;
    while (!slot.querySelector(".cc-cover img") && performance.now() < until) {
      await new Promise(resolve => requestAnimationFrame(resolve));
    }
    if (!slot.querySelector(".cc-cover img")) throw new Error("missing inline cover");
    renderCard(slot, samples[0]);
    if (location.search === "?test") {
      // Simulate switching away and back before the next frame arrives.
      const run = measureCards();
      document.dispatchEvent(new Event("visibilitychange"));
      document.dispatchEvent(new Event("visibilitychange"));
      const error = await run.catch(e => e.message);
      if (error !== "Keep the preview visible") throw new Error("accepted interrupted timings");
    }
    output.textContent = result;
    if (location.search === "?measure") {
      output.textContent += "\n" + JSON.stringify(await measureCards(), null, 2);
    }
  } catch (error) {
    output.textContent = String(error);
    throw error;
  }
}
if (["?test", "?measure"].includes(location.search)) runChecks();
