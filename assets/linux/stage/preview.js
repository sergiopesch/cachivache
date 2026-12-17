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
