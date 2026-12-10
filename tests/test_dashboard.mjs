import assert from "node:assert/strict";
import { test } from "node:test";

const elements = new Map();
globalThis.window = {};
globalThis.HTMLElement = class extends EventTarget {
  append(element) { this.child = element; }
};
globalThis.customElements = { define: (tag, element) => elements.set(tag, element) };
globalThis.document = {
  createElement: (tag) => tag === "ha-form" ? new EventTarget() : new (elements.get(tag))(),
};
await import("../custom_components/einvault/dashboard.js");

const Strategy = elements.get("ll-strategy-dashboard-einvault");
const devices = {
  dog: { id: "dog", identifiers: [["einvault", "entry-a:pet-1"]], name: "Dog" },
  bird: { id: "bird", identifiers: [["einvault", "entry-b:pet-1"]], name: "Bird", name_by_user: "Kiwi" },
  instance: { id: "instance", identifiers: [["einvault", "entry-a"]], name: "EinVault" },
};
const entries = [
  { device_id: "dog", translation_key: "weight", entity_id: "sensor.renamed_scale" },
  { device_id: "dog", translation_key: "walks_today", entity_id: "sensor.walk_count" },
  { device_id: "dog", translation_key: "meals_today", entity_id: "sensor.meal_count" },
  { device_id: "dog", translation_key: "last_activity", entity_id: "sensor.last_activity" },
  { device_id: "dog", translation_key: "activities_today", entity_id: "sensor.activity_count" },
  { device_id: "dog", translation_key: "last_medication", entity_id: "sensor.doses" },
  { device_id: "dog", unique_id: "entry-a:pet-1:quick_log:1", entity_id: "button.routine" },
  { device_id: "dog", entity_id: "todo.renamed_reminders" },
  { device_id: "bird", translation_key: "weight", entity_id: "sensor.bird_weight" },
  { device_id: "bird", translation_key: "meals_today", entity_id: "sensor.bird_meal_count" },
  { device_id: "dog", translation_key: "last_meal", entity_id: "sensor.disabled", disabled_by: "user" },
  { config_entry_id: "entry-a", translation_key: "last_sync", entity_id: "sensor.sync" },
].map((entry) => ({ platform: "einvault", ...entry }));
const hass = {
  devices, language: "en",
  states: { "sensor.sync": { attributes: { weight_history: [
    { companion_id: "pet-1", trend_statistic_id: "einvault:dog_trend" },
  ] } } },
  callWS: async ({ type }) => {
    assert.equal(type, "config/entity_registry/list");
    return entries;
  },
};
const cards = (view) => view.sections.flatMap((section) => section.cards);

test("registers the template and saves the pet chosen in the editor", () => {
  assert.equal(window.customStrategies[0].type, "einvault");
  assert.equal(Strategy.configRequired, true);
  const editor = Strategy.getConfigElement();
  editor.setConfig({ type: "custom:einvault" });
  editor.hass = hass;
  editor.connectedCallback();
  assert.deepEqual(editor.child.schema[0].selector.select.options.map(({ value }) => value), ["all", "dog", "bird"]);
  assert.equal(editor.child.data.language, "de");
  let saved;
  editor.addEventListener("config-changed", (event) => { saved = event.detail.config; });
  editor.child.dispatchEvent(new CustomEvent("value-changed", { detail: { value: { device_id: "bird", language: "en" } } }));
  assert.deepEqual(saved, { type: "custom:einvault", device_id: "bird", language: "en" });
  editor.child.dispatchEvent(new CustomEvent("value-changed", { detail: { value: { device_id: "all", language: "de" } } }));
  assert.deepEqual(saved, { type: "custom:einvault" });
});

test("uses current entity IDs and only the selected pet's buttons, reminders and history", async () => {
  const { views } = await Strategy.generate({ device_id: "dog" }, hass);
  assert.deepEqual(views.map(({ title }) => title), ["Dog"]);
  const generated = cards(views[0]);
  assert(generated.some((card) => card.entity === "sensor.renamed_scale"));
  assert(generated.some((card) => card.entity === "todo.renamed_reminders"));
  assert(generated.some((card) => card.content?.includes("recent_doses")));
  assert.equal(generated.find((card) => card.entity === "button.routine").tap_action.target.entity_id, "button.routine");
  assert.equal(generated.find((card) => card.tap_action?.perform_action === "einvault.log_meal").tap_action.data.device_id, "dog");
  assert.deepEqual(generated.find((card) => card.type === "statistics-graph").entities, [
    { entity: "einvault:dog_trend", name: "Zuletzt bekanntes Gewicht" },
  ]);
  assert(!generated.some((card) => ["sensor.bird_weight", "sensor.disabled"].includes(card.entity)));
});

test("all pets get separate views, with a weight fallback and no unsupported walk cards", async () => {
  const { views } = await Strategy.generate({}, hass);
  assert.deepEqual(views.map(({ title }) => title), ["Dog", "Kiwi"]);
  const bird = cards(views[1]);
  assert.deepEqual(bird.find((card) => card.title === "Gewichtsverlauf").entities, [
    { entity: "sensor.bird_weight", name: "Gewicht" },
  ]);
  assert.deepEqual(bird.find((card) => card.title === "Tageswerte im Verlauf").entities, [
    { entity: "sensor.bird_meal_count", name: "Fütterungen" },
  ]);
  const removed = await Strategy.generate({ device_id: "removed" }, hass);
  assert.match(removed.views[0].cards[0].content, /Kein passendes EinVault-Tier/);
});

test("activity cards default to German and include the daily graph with resolved sensor IDs", async () => {
  const { views } = await Strategy.generate({ device_id: "dog" }, hass);
  const activityCards = views[0].sections.find((section) => section.cards[0].heading === "Aktivitäten").cards;
  assert.equal(activityCards.find((card) => card.entity === "sensor.last_activity").name, "Letzte Aktivität");
  const today = activityCards.find((card) => card.title === "Heutige Einträge");
  assert.deepEqual(today.entity_id, ["sensor.activity_count"]);
  assert.match(today.content, /item\.subtypes \| default\(\[\], true\)/);
  assert.match(today.content, /item\.notes \| default\('', true\)/);
  assert.deepEqual(activityCards.find((card) => card.title === "Tageswerte im Verlauf").entities, [
    { entity: "sensor.meal_count", name: "Fütterungen" },
    { entity: "sensor.walk_count", name: "Spaziergänge" },
  ]);
  const english = await Strategy.generate({ device_id: "dog", language: "en" }, hass);
  assert(cards(english.views[0]).some((card) => card.title === "Today's entries"));
});
