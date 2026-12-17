// Proposed layouts, only for the offline sheet. The real publishers will
// define their own data fields and action IDs. No profile or images here.
const wardrobe = [
  {
    kind: "profile", title: "Your wardrobe profile",
    icon: "M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM4 21v-2a6 6 0 0 1 6-6h4a6 6 0 0 1 6 6v2",
    rows: [["Shirts", "M"], ["Trousers", "32 regular"], ["Budget", "£180"]],
    text: "Three views saved on this computer.",
    choices: ["Retake photos", "Delete profile…"],
  },
  {
    kind: "outfit", title: "A light layer for spring",
    icon: "M8 3 2 6l2 5 3-1v11h10V10l3 1 2-5-6-3a4 4 0 0 1-8 0Z",
    rows: [["Sage overshirt", "£65", "sage"], ["Ecru T-shirt", "£20", "ecru"],
      ["Navy chinos", "£70", "navy"]],
    text: "£155 in total. The cotton overshirt adds warmth without the weight of a coat.",
    choices: ["Try this outfit"],
  },
  {
    kind: "did_you_mean", title: "Which overshirt?",
    icon: "M7 8a5 5 0 1 1 8 4l-3 2v2m0 4v.2",
    text: "Both colours are available in medium.",
    choices: ["Sage", "Navy"],
  },
  {
    kind: "confirm", title: "Delete this profile?",
    icon: "M12 3 2 21h20L12 3Zm0 6v5m0 3v.2",
    text: "This removes the saved photos, measurements and avatar from this computer.",
    choices: ["Keep profile", "Delete profile"],
  },
  {
    kind: "tryon", title: "Virtual try-on",
    icon: "M3 9V4h5m8 0h5v5m0 6v5h-5m-8 0H3v-5m5-3h8m-4-4v8",
    rows: [["Sage overshirt", "M", "sage"], ["View", "Front"]],
    text: "Preparing the outfit preview. Your original photo stays unchanged.",
  },
  {
    kind: "avatar3d", title: "Check the 3D fit",
    icon: "M12 2 3 7v10l9 5 9-5V7L12 2Zm0 20V12L3 7m9 5 9-5",
    rows: [["Reference", "Front photo"], ["Avatar", "Preparing 3D view"]],
    text: "Compare the shape with the original before trying on the outfit.",
  },
  {
    kind: "compare", title: "Compare the two looks",
    icon: "M3 4h7v16H3zM14 4h7v16h-7z",
    rows: [["Sage and ecru", "£155", "sage"], ["Navy and ecru", "£165", "navy"]],
    text: "Both are within budget. The sage overshirt leaves £25 for accessories.",
    choices: ["Choose sage", "Choose navy"],
  },
  {
    kind: "status", title: "Listening",
    icon: "M9 6a3 3 0 0 1 6 0v5a3 3 0 0 1-6 0Zm-4 5a7 7 0 0 0 14 0m-7 7v3",
    text: "Speak when you’re ready. Press Super+T again to stop.",
  },
];

function previewWardrobe(slot, sample) {
  const { kind, title, text, choices = [], icon, rows = [] } = sample;
  const actions = choices.map((label, i) => ({ id: "sample_" + i, label }));
  actions.push({ id: "dismiss", label: "Dismiss" });
  renderCard(slot, {
    type: "card", v: 1, id: "demo-" + kind, kind, title, private: true,
    state: "ready", data: { text }, actions,
  });
  slot.querySelector(".cc-badge path").setAttribute("d", icon);
  const message = slot.querySelector(".cc-message");
  message.className = "cc-muted";
  if (!rows.length) return;
  const details = document.createElement("dl");
  details.className = "demo-details";
  for (const [name, value, colour] of rows) {
    const term = document.createElement("dt");
    term.textContent = name;
    if (colour) term.className = "demo-" + colour;
    const definition = document.createElement("dd");
    definition.textContent = value;
    details.append(term, definition);
  }
  message.before(details);
}

if (location.search === "?wardrobe") {
  const columns = document.querySelectorAll("main section");
  columns.forEach(column => column.replaceChildren());
  wardrobe.forEach((sample, index) => {
    const slot = document.createElement("div");
    slot.className = "demo-wardrobe";
    columns[index < 4 ? 0 : 1].append(slot);
    previewWardrobe(slot, sample);
  });
}
