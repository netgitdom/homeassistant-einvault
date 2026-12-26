// Build a dashboard from the entity and device registries using native cards.
const language = (code) => (de, en) => code.startsWith("de") ? de : en;
const petName = (device) => device.name_by_user || device.name;
const isPetIdentifier = ([domain, id]) => domain === "einvault" && id.includes(":");

window.addEventListener("ll-custom", (event) => {
  const correction = event.detail?.einvault_correction;
  const params = correction || event.detail?.einvault_activity;
  if (!params?.deviceId) return;
  event.composedPath()[0].dispatchEvent(new CustomEvent("show-dialog", {
    bubbles: true,
    composed: true,
    detail: {
      dialogTag: correction ? "einvault-correction-dialog" : "einvault-activity-dialog",
      dialogParams: params,
      dialogImport: () => {
        const url = new URL("activity-dialog.js", import.meta.url);
        url.search = new URL(import.meta.url).search;
        return import(url.href);
      },
    },
  }));
});

function pets(hass) {
  return Object.values(hass.devices)
    .filter((device) => !device.disabled_by && device.identifiers.some(isPetIdentifier))
    .sort((a, b) => petName(a).localeCompare(petName(b), hass.language));
}

class EinVaultDashboardEditor extends HTMLElement {
  singlePet = false;
  #form = document.createElement("ha-form");
  #config = {};
  #hass;

  connectedCallback() {
    this.append(this.#form);
    this.#form.addEventListener("value-changed", this.#onSelection);
  }

  disconnectedCallback() {
    this.#form.removeEventListener("value-changed", this.#onSelection);
  }

  set hass(hass) {
    const updateChoices = this.#hass?.devices !== hass.devices ||
      this.#hass?.language !== hass.language;
    this.#hass = this.#form.hass = hass;
    if (!updateChoices) return;

    const t = language(hass.language);
    const labels = {
      device_id: t("Haustier", "Pet"),
      language: this.singlePet ? t("Sprache der Sektion", "Section language") :
        t("Dashboard-Sprache", "Dashboard language"),
    };
    this.#form.schema = [
      {
        name: "device_id",
        required: true,
        selector: { select: { mode: "dropdown", options: [
          ...(this.singlePet ? [] : [{ value: "all", label: t("Alle Tiere", "All pets") }]),
          ...pets(hass).map((device) => ({ value: device.id, label: petName(device) })),
        ] } },
      },
      {
        name: "language",
        required: true,
        selector: { select: { mode: "dropdown", options: [
          { value: "de", label: t("Deutsch", "German") },
          { value: "en", label: t("Englisch", "English") },
        ] } },
      },
    ];
    this.#form.computeLabel = ({ name }) => labels[name];
  }

  setConfig(config) {
    this.#config = config;
    this.#form.data = {
      device_id: config.device_id || (this.singlePet ? undefined : "all"),
      language: config.language || "de",
    };
  }

  #onSelection = (event) => {
    const { device_id: deviceId, language: selectedLanguage } = event.detail.value;
    const config = { ...this.#config };
    if (deviceId && deviceId !== "all") config.device_id = deviceId;
    else delete config.device_id;
    if (selectedLanguage === "en") config.language = "en";
    else delete config.language;
    this.setConfig(config);
    this.dispatchEvent(new CustomEvent("config-changed", {
      detail: { config }, bubbles: true, composed: true,
    }));
  };
}

function tile(entity, name, options = {}) {
  return entity && { type: "tile", entity, name, ...options };
}

function section(heading, icon, cards) {
  return { type: "grid", cards: [{ type: "heading", heading, icon }, ...cards.filter(Boolean)] };
}

function entityButton(entity, tap_action, options = {}) {
  return { type: "button", ...(entity && { entity }), grid_options: { columns: 4, rows: 2 }, tap_action, ...options };
}

function quickLogSection(device, entries, t) {
  const identifier = device?.identifiers.find(isPetIdentifier)?.[1];
  const cards = identifier ? entries
    .filter((entry) => entry.device_id === device.id && entry.platform === "einvault" &&
      !entry.disabled_by && !entry.hidden_by && entry.entity_id.startsWith("button.") &&
      entry.unique_id?.startsWith(`${identifier}:quick_log:`))
    .map((entry) => entityButton(entry.entity_id, {
      action: "perform-action", perform_action: "button.press", target: { entity_id: entry.entity_id },
      confirmation: { text: t("Diesen Quick Log in EinVault erfassen?", "Run this quick log in EinVault?") },
    }, {
      name: entry.name || entry.original_name || undefined,
      visibility: [{ condition: "state", entity: entry.entity_id, state_not: "unavailable" }],
    })) : [];
  return section(t("Schnellerfassung", "Quick log"), "mdi:plus-circle-outline", cards.length ? cards : [{
    type: "markdown",
    content: identifier
      ? t("Lege eine Schnellaktion für dieses Tier in EinVault an.", "Create a quick log for this pet in EinVault.")
      : t("Wähle ein EinVault-Tier in den Sektionseinstellungen.", "Select an EinVault pet in the section settings."),
  }]);
}

function correctionSection(device, dashboardLanguage) {
  const t = language(dashboardLanguage);
  const cards = device && !device.disabled_by && device.identifiers.some(isPetIdentifier)
    ? [
      ["activity", t("Aktivitäten korrigieren", "Correct activities"), "mdi:clipboard-edit-outline"],
      ["weight", t("Gewichtsmessung löschen", "Delete a weigh-in"), "mdi:scale"],
    ].map(([kind, name, icon]) => entityButton(null, {
      action: "fire-dom-event",
      einvault_correction: { deviceId: device.id, language: dashboardLanguage, kind },
    }, { name, icon, grid_options: { columns: 6, rows: 2 } }))
    : [{ type: "markdown", content: t(
      "Wähle ein EinVault-Tier in den Sektionseinstellungen.",
      "Select an EinVault pet in the section settings.",
    ) }];
  return section(t("Einträge korrigieren", "Correct entries"), "mdi:clipboard-edit-outline", cards);
}

function detailList(entity, title, attribute, details, empty, unavailable, footer = "") {
  return entity && {
    type: "markdown", entity_id: [entity], title,
    content: `{% set items = state_attr(config.entity_id[0], '${attribute}') %}
{% if items is none or is_state(config.entity_id[0], 'unavailable') %}
${unavailable}
{% elif items %}
<ul>
{% for item in items %}
<li>${details}</li>
{% endfor %}
</ul>
${footer}
{% else %}
${empty}
{% endif %}`,
  };
}

function petView(device, entries, hass, dashboardLanguage) {
  const t = language(dashboardLanguage);
  const [, identifier] = device.identifiers.find(isPetIdentifier);
  const [entryId, petId] = identifier.split(":");
  const deviceEntries = entries.filter((entry) => entry.device_id === device.id);
  const sensors = Object.fromEntries(deviceEntries
    .filter((entry) => entry.entity_id.startsWith("sensor."))
    .map((entry) => [entry.translation_key, entry.entity_id]));
  const todo = deviceEntries.find((entry) => entry.entity_id.startsWith("todo."))?.entity_id;
  const syncSensor = entries.find((entry) => entry.config_entry_id === entryId &&
    entry.translation_key === "last_sync")?.entity_id;
  const syncButton = entries.find((entry) => entry.config_entry_id === entryId &&
    entry.translation_key === "refresh" && entry.entity_id.startsWith("button."))?.entity_id;
  const trend = hass.states[syncSensor]?.attributes.weight_history
    ?.find((item) => item.companion_id === petId)?.trend_statistic_id;
  const weightTitle = t("Gewichtsverlauf", "Weight history");
  const weightName = t("Gewicht", "Weight");
  const weightHistory = sensors.weight && (trend ? {
    type: "statistics-graph", title: weightTitle,
    entities: [{ entity: trend, name: t("Zuletzt bekanntes Gewicht", "Last known weight") }],
    days_to_show: 365, period: "day", stat_types: ["mean"],
  } : {
    type: "history-graph", title: weightTitle,
    entities: [{ entity: sensors.weight, name: weightName }], hours_to_show: 168,
  });
  const walksName = t("Spaziergänge", "Walks");
  const dailyHistory = [
    { entity: sensors.meals_today, name: t("Fütterungen", "Meals") },
    { entity: sensors.walks_today, name: walksName },
  ].filter(({ entity }) => entity);
  const dateTime = t("%d.%m.%Y um %H:%M", "%Y-%m-%d at %H:%M");
  return {
    title: petName(device), path: `pet-${device.id}`, icon: "mdi:paw",
    type: "sections", max_columns: 3,
    sections: [
      section(t("Heute", "Today"), "mdi:calendar-today", [
        tile(sensors.profile, t("Profil", "Profile"), { show_entity_picture: true }),
        tile(sensors.last_meal, t("Letzte Fütterung", "Last meal"), { icon: "mdi:food-drumstick" }),
        tile(sensors.walks_today, walksName, { icon: "mdi:dog-side" }),
        tile(sensors.walk_minutes_today, t("Spazierdauer", "Walk duration"), { icon: "mdi:timer-outline" }),
        tile(sensors.weight, weightName),
      ]),
      quickLogSection(device, entries, t),
      section(t("Freie Erfassung", "Manual logging"), "mdi:clipboard-edit-outline", [
        entityButton(null, {
          action: "fire-dom-event",
          einvault_activity: { deviceId: device.id, language: dashboardLanguage },
        }, { name: t("Aktivität erfassen", "Log activity"), icon: "mdi:clipboard-edit-outline" }),
        entityButton(null, {
          action: "fire-dom-event",
          einvault_activity: { deviceId: device.id, language: dashboardLanguage, kind: "weight" },
        }, { name: t("Gewicht erfassen", "Log weight"), icon: "mdi:scale" }),
        syncButton && entityButton(syncButton, {
          action: "perform-action", perform_action: "button.press", target: { entity_id: syncButton },
        }, { name: t("EinVault synchronisieren", "Sync EinVault"), icon: "mdi:sync" }),
      ]),
      section(t("Gesundheit", "Health"), "mdi:heart-pulse", [
        weightHistory,
        tile(sensors.weight_date, t("Zuletzt gewogen", "Last weigh-in")),
        tile(sensors.last_medication, t("Letzte Medikamentengabe", "Last medication dose"), { icon: "mdi:pill" }),
        detailList(sensors.last_medication, t("Letzte Medikamentengaben", "Recent medication doses"), "recent_doses",
          `<strong>{{ item.name | e }}</strong><br>{{ as_local(as_datetime(item.given_at)).strftime('${dateTime}') }}`,
          t("Keine bekannten Medikamentengaben.", "No known medication doses."),
          t("Medikamentengaben sind derzeit nicht verfügbar.", "Medication doses are currently unavailable.")),
        tile(sensors.open_reminders, t("Offene Erinnerungen", "Open reminders"), { icon: "mdi:bell-outline" }),
        tile(sensors.next_reminder, t("Nächste fällige Erinnerung", "Next due reminder")),
        detailList(sensors.open_reminders, t("Erinnerungen", "Reminders"), "reminders",
          `<strong>{{ item.title | e }}</strong><br>{{ as_local(as_datetime(item.due_at)).strftime('${dateTime}') }}` +
          `{% if as_datetime(item.due_at) < now() %} · ${t("Überfällig", "Overdue")}{% endif %}` +
          "{% if item.description | default('', true) | trim %}<br>{{ item.description | trim | e }}{% endif %}",
          t("Keine offenen Erinnerungen.", "No open reminders."),
          t("Erinnerungen sind derzeit nicht verfügbar.", "Reminders are currently unavailable.")),
        todo && { type: "todo-list", entity: todo, title: t("Erinnerungen erledigen", "Complete reminders"),
          hide_create: true, hide_completed: true, hide_section_headers: true, display_order: "duedate_asc" },
      ]),
      section(t("Aktivitäten", "Activities"), "mdi:clipboard-text-clock-outline", [
        tile(sensors.last_activity, t("Letzte Aktivität", "Last activity"), { icon: "mdi:paw" }),
        tile(sensors.activities_today, t("Aktivitäten heute", "Activities today"), { icon: "mdi:counter" }),
        detailList(sensors.activities_today, t("Heutige Einträge", "Today's entries"), "activities",
          `<strong>{{ as_local(as_datetime(item.logged_at)).strftime('%H:%M') }}</strong> · {{ item.name | e }}` +
          "{% if item.duration_minutes | default(none) is not none %} · {{ item.duration_minutes }} min{% endif %}" +
          "{% if item.subtypes | default([], true) %} · {{ item.subtypes | join(', ') | e }}{% endif %}" +
          `{% if item.notes | default('', true) | trim %}<br><strong>${t("Notizen", "Notes")}</strong> · {{ item.notes | trim | e }}{% endif %}`,
          t("Für heute sind keine Aktivitäten erfasst.", "No activities logged today."),
          t("Aktivitäten sind derzeit nicht verfügbar.", "Activities are currently unavailable."),
          `{% if states(config.entity_id[0]) | int(0) > items | count %}${t("Angezeigt werden die {{ items | count }} neuesten Einträge.", "Showing the {{ items | count }} most recent entries.")}{% endif %}`),
        dailyHistory.length > 0 && { type: "history-graph",
          title: t("Tageswerte im Verlauf", "Daily values over time"), hours_to_show: 48, entities: dailyHistory },
      ]),
      correctionSection(device, dashboardLanguage),
    ],
  };
}

class EinVaultDashboardStrategy extends HTMLElement {
  static configRequired = true;
  static registryDependencies = ["devices", "entities"];

  static getCreateSuggestions() {
    return { title: "EinVault", icon: "mdi:paw" };
  }

  static getConfigElement() {
    return document.createElement("einvault-dashboard-editor");
  }

  static async generate(config, hass) {
    const devices = pets(hass).filter((device) => !config.device_id || device.id === config.device_id);
    const dashboardLanguage = config.language || "de";
    const t = language(dashboardLanguage);
    if (!devices.length) {
      return { title: "EinVault", views: [{ title: "EinVault", path: "pets", cards: [{
        type: "markdown", content: t(
          "Kein passendes EinVault-Tier gefunden. Prüfe die EinVault-Integration oder die Tierwahl in den Dashboard-Einstellungen.",
          "No matching EinVault pet found. Check the EinVault integration or change the pet in the dashboard settings.",
        ),
      }] }] };
    }
    const entries = (await hass.callWS({ type: "config/entity_registry/list" }))
      .filter((entry) => entry.platform === "einvault" && !entry.disabled_by && !entry.hidden_by);
    return { title: "EinVault", views: devices.map((device) => petView(device, entries, hass, dashboardLanguage)) };
  }
}

class EinVaultQuickLogsStrategy extends HTMLElement {
  static registryDependencies = ["devices", "entities"];

  static getStubConfig() {
    return { type: "custom:einvault-quick-logs" };
  }

  static getConfigElement() {
    const editor = document.createElement("einvault-dashboard-editor");
    editor.singlePet = true;
    return editor;
  }

  static async generate(config, hass) {
    const device = hass.devices[config.device_id];
    const entries = device && !device.disabled_by
      ? await hass.callWS({ type: "config/entity_registry/list" }) : [];
    return quickLogSection(device?.disabled_by ? undefined : device, entries, language(config.language || "de"));
  }
}

class EinVaultCorrectionsStrategy extends HTMLElement {
  static registryDependencies = ["devices"];
  static getConfigElement = EinVaultQuickLogsStrategy.getConfigElement;

  static getStubConfig() {
    return { type: "custom:einvault-corrections" };
  }

  static async generate(config, hass) {
    return correctionSection(hass.devices[config.device_id], config.language || "de");
  }
}

customElements.define("einvault-dashboard-editor", EinVaultDashboardEditor);
customElements.define("ll-strategy-dashboard-einvault", EinVaultDashboardStrategy);
customElements.define("ll-strategy-section-einvault-quick-logs", EinVaultQuickLogsStrategy);
customElements.define("ll-strategy-section-einvault-corrections", EinVaultCorrectionsStrategy);
window.customStrategies ||= [];
window.customStrategies.push(
  {
    type: "einvault", strategyType: "dashboard", name: "EinVault",
    description: "Daily pet care with quick logging, weight history, medication doses and reminders.",
  },
  {
    type: "einvault-quick-logs", strategyType: "section", name: "EinVault Quick Logs",
    description: "Quick logs configured in EinVault for the selected pet.",
  },
  {
    type: "einvault-corrections", strategyType: "section", name: "EinVault Corrections",
    description: "Correct activities or delete weight entries for the selected pet.",
  },
);
