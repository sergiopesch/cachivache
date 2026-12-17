// Static fixtures, never sent to the brain or a provider.
const samples = [
  {
    kind: "info", title: "Weather in London",
    data: {
      variant: "weather", place: "London",
      now: { temp_c: 12, summary: "Light rain", icon: "rain" },
      hours: ["rain", "rain", "cloud", "sun", "sun", "moon"].map((icon, i) => ({
        t: (14 + i) + ":00", icon, temp_c: [12, 12, 13, 14, 13, 11][i],
      })),
    },
  },
  {
    kind: "system", title: "Volume changed",
    data: { what: "volume", from: "40%", to: "30%", undoable: true },
    actions: [{ id: "undo", label: "Undo" }],
  },
  {
    kind: "answer", title: "When will the rain stop?",
    data: {
      text: "The rain should clear by 16:00. Expect a little sunshine before dusk.",
      sources: [{ title: "Hourly forecast", url: "https://weather.example/london" }],
    },
  },
  {
    kind: "results", title: "Walks along the Thames",
    data: {
      query: "Walks along the Thames",
      items: [
        { title: "South Bank", url: "https://walks.example/south-bank",
          snippet: "Follow the river from Waterloo Bridge to Tate Modern. Allow 25 minutes." },
        { title: "The towpath at Richmond", url: "https://parks.example/richmond",
          snippet: "A quiet 3 km stretch past the gardens and down to the lock." },
        { title: "Greenwich to the Cutty Sark", url: "https://trails.example/greenwich",
          snippet: "Take the riverside path for views across the water to the Isle of Dogs." },
      ],
    },
  },
].map((sample, i) => ({
  type: "card", v: 1, id: "demo-" + i, state: "ready", private: false, ...sample,
  actions: [...(sample.actions || []), { id: "dismiss", label: "Dismiss" }],
}));

const slots = samples.map((card, i) => {
  const slot = document.createElement("div");
  document.querySelector(i < 2 ? "#left" : "#right").append(slot);
  renderCard(slot, card);
  return slot;
});

// Mirrors camera_card(view) in the brain. No image or camera access.
const cameraSamples = [
  ["Front · 1 of 3", "front", 1, "waiting", "Step back so I can see all of you", 0, false],
  ["Side · 2 of 3", "side", 2, "countdown", "", 2, true],
  ["Back · 3 of 3", "back", 3, "steady", "Hold still", 0, true],
  ["Dry run: no photo saved", null, 3, "done", "", 0, false],
].map(([title, pose, step, phase, hint, countdown, saving], i) => ({
  type: "card", v: 1, id: "pose-" + i, kind: "camera", state: "ready", title,
  private: true, actions: [],
  data: { pose, step, of: 3, phase, hint, countdown, saving, text: countdown ? String(countdown) : hint },
}));

if (location.search === "?camera") {
  cameraSamples.forEach((card, i) => renderCard(slots[i], card));
}

// A small local JPEG exercises optional artwork without using a real cover.
function sampleCover(size) {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = size;
  const ctx = canvas.getContext("2d");
  const sky = ctx.createLinearGradient(0, 0, 0, size);
  sky.addColorStop(0, "#343580");
  sky.addColorStop(.54, "#fc9087");
  sky.addColorStop(1, "#1e2469");
  ctx.fillStyle = sky;
  ctx.fillRect(0, 0, size, size);
  ctx.fillStyle = "#ffdfa0";
  ctx.beginPath();
  ctx.arc(.6 * size, .44 * size, .23 * size, 0, 2 * Math.PI);
  ctx.fill();
  ctx.fillStyle = "#29265a";
  for (let i = 0; i < 10; i++) {
    ctx.fillRect(0, (.54 + .05 * i) * size, size, (.01 + .005 * i) * size);
  }
  return canvas.toDataURL("image/jpeg");
}

const musicSample = {
  type: "card", v: 1, id: "demo-music", kind: "info", title: "Tide", private: true,
  state: "ready", actions: [{ id: "dismiss", label: "Dismiss" }],
  data: {
    variant: "now_playing", track: "Tide", artists: ["Ada Lake"], album: "Low Sun",
    source: "Spotify", status: "Playing", text: "Ada Lake · Low Sun", artwork: sampleCover(192),
  },
};

if (location.search === "?music") {
  renderCard(slots[0], musicSample);
  renderCard(slots[2], {
    ...musicSample, id: "demo-paused", title: "Northbound",
    data: { ...musicSample.data, track: "Northbound", artists: ["Mira Dale", "Leo West"],
      album: "Port of Call", status: "Paused", artwork: null },
  });
  slots[1].remove();
  slots[3].remove();
}

// A fictional garment for the offline product sheet. Never fetch a shop photo.
function sampleJacket(colour, trim) {
  const canvas = document.createElement("canvas");
  canvas.width = 160;
  canvas.height = 200;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#edeae5";
  ctx.fillRect(0, 0, 160, 200);
  ctx.fillStyle = colour;
  ctx.fill(new Path2D("M61 26H99L134 43L151 160L128 164L114 90L117 177H43L46 90L32 164L9 160L26 43Z"));
  ctx.fillStyle = trim;
  ctx.fill(new Path2D("M61 24H99L108 51L91 45L80 65L69 45L52 51Z M49 111H71V139H49Z M89 111H111V139H89Z"));
  ctx.fillStyle = "#d8d5cd";
  ctx.fill(new Path2D("M65 25H95L80 51Z M79 51H81V177H79Z"));
  return canvas.toDataURL("image/jpeg");
}

// Synthetic product records, shaped like products_card() in the brain.
const jackets = [
  { brand: "Uniqlo", name: "Utility jacket", price: "£59.90", in_stock: true,
    sizes: ["S", "M", "L", "XL"], url: "https://shop.example/utility", image: "https://shop.example/one.jpg" },
  { brand: "Zara", name: "Relaxed twill jacket · Navy", price: "£69.99", in_stock: false,
    sizes: [], url: "https://shop.example/twill" },
  { brand: "Burberry", name: "Short cotton gabardine jacket · Men, Cotton", price: "£1,250.00", in_stock: null,
    sizes: [], url: "https://shop.example/gabardine" },
];
const productSample = {
  type: "card", v: 1, id: "shop", kind: "products", state: "ready", private: false,
  title: "Black jackets", data: { items: jackets }, actions: [{ id: "dismiss", label: "Dismiss" }],
};
if (location.search === "?products") {
  slots[1].remove();
  slots[3].remove();
  renderCard(slots[0], { ...productSample, id: "searching", state: "pending", data: { items: jackets.slice(0, 1) } });
  const items = [
    { ...jackets[0], thumb: sampleJacket("#282936", "#424453") },
    { ...jackets[1], thumb: sampleJacket("#293c5b", "#415577") },
    jackets[2],
  ];
  renderCard(slots[2], { ...productSample, data: { items } });
}
