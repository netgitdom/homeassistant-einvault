import assert from "node:assert/strict";
import { test } from "node:test";

const elements = new Map();
globalThis.window = new EventTarget();
globalThis.HTMLElement = class extends EventTarget {
  append(element) { this.child = element; }
};
globalThis.customElements = { define: (tag, element) => elements.set(tag, element) };
globalThis.document = {
  createElement: (tag) => tag === "ha-form" ? new EventTarget() : new (elements.get(tag))(),
};
await import("../custom_components/einvault/dashboard.js");
const { activityChoices } = await import("../custom_components/einvault/activity-dialog.js");

const Strategy = elements.get("ll-strategy-dashboard-einvault");
const QuickLogs = elements.get("ll-strategy-section-einvault-quick-logs");
const Corrections = elements.get("ll-strategy-section-einvault-corrections");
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
  { device_id: "dog", unique_id: "entry-a:pet-1:custom_activity:1", entity_id: "button.custom" },
  { device_id: "dog", unique_id: "entry-a:pet-1:walk_30_minutes", entity_id: "button.walk" },
  { device_id: "dog", entity_id: "todo.renamed_reminders" },
  { device_id: "bird", translation_key: "weight", entity_id: "sensor.bird_weight" },
  { device_id: "bird", translation_key: "meals_today", entity_id: "sensor.bird_meal_count" },
  { device_id: "dog", translation_key: "last_meal", entity_id: "sensor.disabled", disabled_by: "user" },
  { config_entry_id: "entry-a", translation_key: "last_sync", entity_id: "sensor.sync" },
  { config_entry_id: "entry-a", translation_key: "refresh", entity_id: "button.sync" },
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
  assert.deepEqual(generated.find((card) => card.type === "statistics-graph").entities, [
    { entity: "einvault:dog_trend", name: "Zuletzt bekanntes Gewicht" },
  ]);
  assert(!generated.some((card) => ["sensor.bird_weight", "sensor.disabled"].includes(card.entity)));
});

test("quick logging contains only EinVault Quick Logs and free logging opens a dialog", async () => {
  const { views } = await Strategy.generate({
    quick_scripts: { dog: ["script.old_button"] },
  }, hass);
  const [dog, bird] = views;
  const quickLog = dog.sections.find(({ cards }) => cards[0].heading === "Schnellerfassung").cards;
  assert.deepEqual(quickLog.slice(1).map(({ entity }) => entity), ["button.routine"]);
  assert.deepEqual(quickLog[1].visibility, [
    { condition: "state", entity: "button.routine", state_not: "unavailable" },
  ]);
  const manual = dog.sections.find(({ cards }) => cards[0].heading === "Freie Erfassung").cards;
  assert.deepEqual(manual[1].tap_action, {
    action: "fire-dom-event", einvault_activity: { deviceId: "dog", language: "de" },
  });
  assert.equal(manual.find(card => card.name === "EinVault synchronisieren").tap_action.target.entity_id, "button.sync");
  assert(!cards(bird).some((card) => card.entity === "button.sync"));

  let opened;
  window.addEventListener("show-dialog", (event) => { opened = event.detail; }, { once: true });
  window.dispatchEvent(new CustomEvent("ll-custom", { detail: manual[1].tap_action }));
  assert.equal(opened.dialogTag, "einvault-activity-dialog");
  assert.deepEqual(opened.dialogParams, { deviceId: "dog", language: "de" });
});

test("the onboarded dashboard opens weight logging for the selected pet", async () => {
  const { views } = await Strategy.generate({ device_id: "bird", language: "en" }, hass);
  const manual = views[0].sections.find(({ cards }) => cards[0].heading === "Manual logging");
  const weighIn = manual.cards.find(card => card.name === "Log weight");
  let opened;
  window.addEventListener("show-dialog", (event) => { opened = event.detail; }, { once: true });
  window.dispatchEvent(new CustomEvent("ll-custom", { detail: weighIn.tap_action }));
  assert.equal(opened.dialogTag, "einvault-activity-dialog");
  assert.deepEqual(opened.dialogParams, { deviceId: "bird", language: "en", kind: "weight" });
});

test("manual dashboards can add a self-updating quick-log section for one pet", async () => {
  const registered = window.customStrategies.find(({ strategyType }) => strategyType === "section");
  assert.equal(registered.type, "einvault-quick-logs");
  const stub = QuickLogs.getStubConfig();
  const editor = QuickLogs.getConfigElement();
  editor.setConfig(stub);
  editor.hass = hass;
  editor.connectedCallback();
  assert.deepEqual(editor.child.schema[0].selector.select.options.map(({ value }) => value), ["dog", "bird"]);
  const preview = await QuickLogs.generate(stub, hass);
  assert.match(preview.cards[1].content, /Wähle ein EinVault-Tier/);

  const config = { ...stub, device_id: "dog", language: "en" };
  const original = await QuickLogs.generate(config, hass);
  assert.equal(original.cards[0].heading, "Quick log");
  assert.deepEqual(original.cards.slice(1).map(({ entity }) => entity), ["button.routine"]);
  const updated = await QuickLogs.generate(config, {
    ...hass,
    callWS: async () => [
      ...entries,
      { device_id: "dog", platform: "einvault", unique_id: "entry-a:pet-1:quick_log:2", entity_id: "button.new" },
      { device_id: "bird", platform: "einvault", unique_id: "entry-b:pet-1:quick_log:3", entity_id: "button.other_pet" },
      { device_id: "dog", platform: "einvault", unique_id: "entry-a:pet-1:quick_log:4", entity_id: "button.inactive", disabled_by: "user" },
    ],
  });
  assert.deepEqual(updated.cards.slice(1).map(({ entity }) => entity), ["button.routine", "button.new"]);
  assert.deepEqual(QuickLogs.registryDependencies, ["devices", "entities"]);
});

test("the activity dialog offers species-specific fields and live custom activity names", () => {
  const custom_activities = [{ id: "custom-1", name: "Suchspiel", has_duration: true }];
  const medications = [{ id: "medicine-1", name: "Testmedikament" }];
  const dog = activityChoices({ species: "dog", custom_activities, medications }, true);
  const cat = activityChoices({ species: "cat", custom_activities }, false);
  assert(dog.some(({ type }) => type === "bathroom"));
  assert(!dog.some(({ type }) => type === "litter"));
  assert.deepEqual(cat.find(({ type }) => type === "walk").subtypes, [{ value: "leash", label: "On leash" }]);
  assert(dog.find(({ type }) => type === "walk").subtypes.some(({ value }) => value === "offleash"));
  assert.deepEqual(dog.find(({ id }) => id === "custom-1"), {
    value: "custom:custom-1", type: "other", label: "Suchspiel",
    id: "custom-1", hasDuration: true, subtypes: [],
  });
  assert.deepEqual(dog.at(-1), {
    value: "medication:medicine-1", label: "Medikament: Testmedikament",
    medicationId: "medicine-1", subtypes: [],
  });
  assert(!cat.some(({ medicationId }) => medicationId));
});

test("the dashboard and standalone section open corrections for the selected pet", async () => {
  const { views } = await Strategy.generate({ device_id: "dog" }, hass);
  const generated = views[0].sections.find(({ cards }) => cards[0].heading === "Einträge korrigieren");
  const config = { ...Corrections.getStubConfig(), device_id: "dog" };
  assert.deepEqual(await Corrections.generate(config, hass), generated);
  const [activity, weight] = generated.cards.slice(1);
  assert.equal(activity.tap_action.einvault_correction.kind, "activity");
  assert.equal(weight.tap_action.einvault_correction.kind, "weight");

  let opened;
  window.addEventListener("show-dialog", (event) => { opened = event.detail; }, { once: true });
  window.dispatchEvent(new CustomEvent("ll-custom", { detail: weight.tap_action }));
  assert.equal(opened.dialogTag, "einvault-correction-dialog");
  assert.deepEqual(opened.dialogParams, { deviceId: "dog", language: "de", kind: "weight" });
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
