// EinVault's activity types and subtypes as exposed by the Bearer API.
const activityTypes = {
  walk: ["Spaziergang", "Walk", ["leash", "offleash", "hike"]],
  meal: ["Fütterung", "Meal", ["breakfast", "lunch", "dinner", "snack"]],
  bathroom: ["Geschäft", "Bathroom", ["pee", "poop"]],
  litter: ["Katzenklo", "Litter box", ["pee", "poop", "scoop", "change"]],
  treat: ["Leckerli", "Treat", ["chew", "dental", "training"]],
  play: ["Spielen", "Play", ["fetch", "tug", "puzzle", "social", "chase"]],
  grooming: ["Pflege", "Grooming", ["bath", "brush", "trim", "nails", "teeth", "ears"]],
  other: ["Sonstiges", "Other", []],
};
const subtypeLabels = {
  leash: ["An der Leine", "On leash"], offleash: ["Ohne Leine", "Off leash"],
  hike: ["Wanderung", "Hike"], breakfast: ["Frühstück", "Breakfast"],
  lunch: ["Mittagessen", "Lunch"], dinner: ["Abendessen", "Dinner"], snack: ["Snack", "Snack"],
  pee: ["Urin", "Pee"], poop: ["Kot", "Poop"], scoop: ["Gereinigt", "Scooped"],
  change: ["Streu gewechselt", "Litter changed"], chew: ["Kauartikel", "Chew"],
  dental: ["Zahnpflege", "Dental"], training: ["Belohnung fürs Training", "Training reward"],
  fetch: ["Apportieren", "Fetch"], tug: ["Zerrspiel", "Tug"], puzzle: ["Denkspiel", "Puzzle"],
  social: ["Mit Freunden", "Social"], chase: ["Jagdspiel", "Chase"], bath: ["Baden", "Bath"],
  brush: ["Bürsten", "Brush"], trim: ["Trimmen", "Trim"], nails: ["Krallenpflege", "Nails"],
  teeth: ["Zähne", "Teeth"], ears: ["Ohren", "Ears"],
};

export function activityChoices({ species, custom_activities, medications = [] }, de) {
  const languageIndex = de ? 0 : 1;
  const types = Object.entries(activityTypes).filter(([type]) =>
    (type !== "bathroom" || species === "dog") &&
    (type !== "litter" || species === "cat") &&
    (type !== "walk" || ["dog", "cat"].includes(species))
  );
  return [
    ...types.map(([type, [german, english, values]]) => {
      let subtypes = values;
      if (type === "walk" && species === "cat") subtypes = ["leash"];
      if (type === "play" && species === "dog") subtypes = ["fetch", "tug", "puzzle", "social"];
      if (type === "play" && species === "cat") subtypes = ["puzzle", "social", "chase"];
      if (type === "play" && !["dog", "cat"].includes(species)) subtypes = ["puzzle", "social"];
      return {
        value: type, type, label: de ? german : english,
        hasDuration: ["walk", "play", "grooming"].includes(type),
        subtypes: subtypes.map((value) => ({ value, label: subtypeLabels[value][languageIndex] })),
      };
    }),
    ...custom_activities.map(({ id, name, has_duration: hasDuration }) => ({
      value: `custom:${id}`, type: "other", label: name, id, hasDuration, subtypes: [],
    })),
    ...medications.map(({ id, name }) => ({
      value: `medication:${id}`, label: `${de ? "Medikament" : "Medication"}: ${name}`,
      medicationId: id, subtypes: [],
    })),
  ];
}

const dialogStyle = `
      <style>
        dialog {
          width: min(460px, calc(100vw - 32px)); max-height: calc(100dvh - 32px);
          box-sizing: border-box; border: 0; border-radius: var(--ha-card-border-radius, 12px);
          padding: 24px; color: var(--primary-text-color); background: var(--card-background-color);
          font: inherit;
        }
        dialog::backdrop { background: rgb(0 0 0 / 55%); }
        h2 { margin: 0; font-size: 1.3em; }
        #pet { margin: 4px 0 16px; color: var(--secondary-text-color); }
        form { display: grid; gap: 16px; }
        label { display: grid; gap: 6px; }
        [hidden] { display: none !important; }
        .pagination { display: flex; gap: 8px; }
        #delete { color: var(--error-color); }
        #record-detail { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
        input:not([type="checkbox"]), select, textarea {
          font: inherit; color: var(--primary-text-color);
          background: var(--secondary-background-color);
          border: 1px solid var(--divider-color);
          padding: 8px; border-radius: 6px; width: 100%; box-sizing: border-box;
        }
        fieldset { border: 1px solid var(--divider-color); border-radius: 6px; }
        fieldset label, #dose-field { display: flex; align-items: center; padding: 3px 0; }
        #dose-field[hidden] { display: none; }
        .actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 20px; }
        button {
          font: inherit; color: var(--primary-text-color); background: var(--secondary-background-color);
          border: 0; border-radius: 20px; padding: 8px 16px; min-height: 40px; cursor: pointer;
        }
        #save { color: var(--text-primary-color); background: var(--primary-color); }
        button:disabled { opacity: 0.55; cursor: default; }
        #message { margin-bottom: 12px; }
        #message[role="alert"] { color: var(--error-color); }
      </style>
`;

class EinVaultActivityDialog extends HTMLElement {
  #elements;
  #session;
  #choices = [];
  #pending = false;
  #lastAttempt;

  constructor() {
    super();
    const root = this.attachShadow({ mode: "open" });
    root.innerHTML = `
      ${dialogStyle}
      <dialog aria-labelledby="heading">
        <h2 id="heading"></h2>
        <p id="pet"></p>
        <div id="message" hidden></div>
        <form id="activity-form">
          <label id="activity-field"><span id="activity-label"></span><select id="activity" required></select></label>
          <label id="weight-field" hidden><span id="weight-label"></span>
            <input id="weight" type="text" inputmode="decimal" pattern="[0-9]*[.,][0-9]+|[0-9]+" required disabled>
          </label>
          <label id="unit-field" hidden><span id="unit-label"></span>
            <select id="unit" disabled>
              <option value="kg">kg</option>
              <option value="lbs">lb</option>
              <option value="g">g</option>
              <option value="oz">oz</option>
            </select>
          </label>
          <label id="duration-field" hidden><span id="duration-label"></span>
            <input id="duration" type="number" min="1" max="480" step="1"></label>
          <fieldset id="subtypes" hidden><legend id="subtypes-label"></legend><div id="choices"></div></fieldset>
          <label><span id="timestamp-label"></span><input id="timestamp" type="datetime-local"></label>
          <label><span id="notes-label"></span><textarea id="notes" rows="3" maxlength="5000"></textarea></label>
          <label id="dose-field" hidden><input id="dose-confirmed" type="checkbox">
            <span id="dose-label"></span></label>
        </form>
        <div class="actions">
          <button id="cancel" type="button"></button>
          <button id="save" type="submit" form="activity-form"></button>
        </div>
      </dialog>`;
    this.#elements = {
      dialog: root.querySelector("dialog"),
      ...Object.fromEntries([...root.querySelectorAll("[id]")].map((element) => [element.id, element])),
    };
    const { dialog, activity, cancel } = this.#elements;
    dialog.addEventListener("cancel", (event) => {
      if (this.#pending) event.preventDefault();
    });
    dialog.addEventListener("close", () => {
      this.#session = undefined;
      this.dispatchEvent(new CustomEvent("dialog-closed", {
        detail: { dialog: this.localName }, bubbles: true, composed: true,
      }));
    });
    activity.addEventListener("change", () => this.#updateFields());
    cancel.addEventListener("click", () => this.closeDialog());
    this.#elements["activity-form"].addEventListener("submit", (event) => {
      event.preventDefault();
      this.#submit();
    });
  }

  async showDialog(params) {
    if (this.#pending) return;
    this.#session = params;
    this.#lastAttempt = undefined;
    const t = (de, en) => params.language === "de" ? de : en;
    const weighing = params.kind === "weight";
    const { dialog, activity, weight, unit, save, cancel } = this.#elements;
    this.#elements.heading.textContent = weighing
      ? t("Gewicht erfassen", "Log weight") : t("Aktivität erfassen", "Log activity");
    this.#elements.pet.textContent = "";
    const form = this.#elements["activity-form"];
    form.reset();
    form.hidden = true;
    save.disabled = true;
    cancel.textContent = t("Abbrechen", "Cancel");
    save.textContent = t("Speichern", "Save");
    this.#elements["activity-label"].textContent = t("Aktivität", "Activity");
    this.#elements["weight-label"].textContent = t("Gewicht", "Weight");
    this.#elements["unit-label"].textContent = t("Einheit", "Unit");
    this.#elements["activity-field"].hidden = activity.disabled = weighing;
    this.#elements["weight-field"].hidden = weight.disabled = !weighing;
    this.#elements["unit-field"].hidden = unit.disabled = !weighing;
    this.#elements["duration-label"].textContent = t("Dauer (Minuten)", "Duration (minutes)");
    this.#elements["subtypes-label"].textContent = t("Untertypen", "Subtypes");
    this.#elements["timestamp-label"].textContent = t("Zeitpunkt (optional)", "Time (optional)");
    this.#elements["notes-label"].textContent = t("Notizen", "Notes");
    this.#elements["dose-label"].textContent = t(
      "Ich habe dieses Medikament bereits gegeben.", "I have already given this medication.",
    );
    // The Home Assistant dialog manager attaches the element after showDialog().
    queueMicrotask(() => {
      if (this.#session === params && this.isConnected && !dialog.open) dialog.showModal();
    });

    if (weighing) {
      const pet = this.hass.devices[params.deviceId];
      this.#elements.pet.textContent = pet?.name_by_user || pet?.name || "";
      unit.value = this.hass.config?.unit_system?.mass === "lb" ? "lbs" : "kg";
      this.#updateFields();
      form.hidden = false;
      this.#showMessage("");
      return;
    }

    this.#showMessage(t("Aktivitäten werden geladen…", "Loading activities…"));
    try {
      const options = await this.hass.callWS({
        type: "einvault/activity_options", device_id: params.deviceId,
      });
      if (this.#session !== params) return;
      this.#choices = activityChoices(options, params.language === "de");
      this.#elements.pet.textContent = options.name;
      activity.replaceChildren(
        new Option(t("Aktivität auswählen", "Select an activity"), ""),
        ...this.#choices.map(({ label, value }) => new Option(label, value)),
      );
      this.#updateFields();
      form.hidden = false;
      this.#showMessage("");
    } catch (error) {
      if (this.#session === params) this.#showMessage(error.message || String(error), true);
    }
  }

  closeDialog() {
    if (this.#pending) return false;
    this.#session = undefined;
    this.#elements.dialog.close();
    return true;
  }

  #showMessage(message, error = false) {
    const element = this.#elements.message;
    element.textContent = message;
    element.hidden = !message;
    element.setAttribute("role", error ? "alert" : "status");
  }

  #updateFields() {
    const { activity, duration, choices, subtypes, save } = this.#elements;
    const weighing = this.#session?.kind === "weight";
    const selected = weighing ? undefined : this.#choices.find(({ value }) => value === activity.value);
    this.#elements["duration-field"].hidden = !selected?.hasDuration;
    duration.disabled = !selected?.hasDuration;
    duration.value = "";
    choices.replaceChildren(...(selected?.subtypes ?? []).map(({ value, label }) => {
      const element = document.createElement("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.value = value;
      element.append(input, label);
      return element;
    }));
    subtypes.hidden = !selected?.subtypes.length;
    this.#elements["dose-field"].hidden = !selected?.medicationId;
    const confirmed = this.#elements["dose-confirmed"];
    confirmed.checked = false;
    confirmed.required = Boolean(selected?.medicationId);
    confirmed.disabled = !selected?.medicationId;
    save.disabled = !weighing && !selected;
  }

  async #submit() {
    const { activity, duration, choices, weight, unit, timestamp, notes, save, cancel, dialog } = this.#elements;
    const form = this.#elements["activity-form"];
    const session = this.#session;
    if (!session || this.#pending || !form.reportValidity()) return;

    const data = { device_id: session.deviceId };
    let action;
    if (session.kind === "weight") {
      const value = Number(weight.value.replace(",", "."));
      if (!Number.isFinite(value) || value <= 0) {
        this.#showMessage(session.language === "de"
          ? "Gib ein Gewicht größer als null ein." : "Enter a weight greater than zero.", true);
        weight.focus();
        return;
      }
      action = "log_weight";
      data.weight = value;
      data.unit = unit.value;
    } else {
      const selected = this.#choices.find(({ value }) => value === activity.value);
      if (!selected) return;
      action = selected.medicationId ? "log_medication" : "log_activity";
      const subtypes = [...choices.querySelectorAll("input:checked")].map(({ value }) => value);
      if (selected.medicationId) data.medication_id = selected.medicationId;
      else data.type = selected.type;
      if (selected.id) data.custom_activity_id = selected.id;
      if (selected.hasDuration && duration.value) data.duration_minutes = Number(duration.value);
      if (subtypes.length) data.subtypes = subtypes;
    }
    if (timestamp.value) data.timestamp = timestamp.value;
    if (notes.value.trim()) data.notes = notes.value;

    const payload = JSON.stringify(data);
    if (this.#lastAttempt?.payload !== payload) {
      const numbers = crypto.getRandomValues(new Uint32Array(4));
      const key = Array.from(numbers, (value) => value.toString(16).padStart(8, "0")).join("");
      this.#lastAttempt = { payload, key };
    }
    data.idempotency_key = this.#lastAttempt.key;
    this.#pending = save.disabled = cancel.disabled = true;
    form.inert = true;
    this.#showMessage("");
    try {
      await this.hass.callService("einvault", action, data);
      dialog.close();
    } catch (error) {
      this.#showMessage(error.message || String(error), true);
    } finally {
      this.#pending = save.disabled = cancel.disabled = false;
      form.inert = false;
    }
  }
}

customElements.define("einvault-activity-dialog", EinVaultActivityDialog);

class EinVaultCorrectionDialog extends HTMLElement {
  #elements;
  #session;
  #data;
  #offsets = [0];
  #saving = false;

  constructor() {
    super();
    const root = this.attachShadow({ mode: "open" });
    root.innerHTML = `
      ${dialogStyle}
      <dialog aria-labelledby="heading">
        <h2 id="heading"></h2>
        <p id="pet"></p>
        <p id="message" role="status" hidden></p>
        <form id="form" hidden>
          <label><span id="record-label"></span><select id="record" required></select></label>
          <div class="pagination">
            <button type="button" id="previous"></button>
            <button type="button" id="next"></button>
          </div>
          <p id="record-detail" hidden></p>
          <label id="timestamp-field" hidden><span id="timestamp-label"></span>
            <input id="timestamp" type="datetime-local" step="1"></label>
          <label id="duration-field" hidden><span id="duration-label"></span>
            <input id="duration" type="number" min="1" max="480" step="1"></label>
          <label id="notes-field" hidden><span id="notes-label"></span>
            <textarea id="notes" rows="3" maxlength="5000"></textarea></label>
        </form>
        <div class="actions">
          <button type="button" id="cancel"></button>
          <button type="button" id="delete" hidden></button>
          <button type="submit" form="form" id="save" hidden></button>
        </div>
      </dialog>`;
    this.#elements = {
      dialog: root.querySelector("dialog"),
      ...Object.fromEntries([...root.querySelectorAll("[id]")].map((element) => [element.id, element])),
    };
    const elements = this.#elements;
    elements.dialog.addEventListener("cancel", (event) => {
      if (this.#saving) event.preventDefault();
    });
    elements.dialog.addEventListener("close", () => {
      if (elements.dialog.open) return;
      this.#session = undefined;
      this.dispatchEvent(new CustomEvent("dialog-closed", {
        detail: { dialog: this.localName }, bubbles: true, composed: true,
      }));
    });
    elements.cancel.addEventListener("click", () => this.closeDialog());
    elements.record.addEventListener("change", () => this.#selectRecord());
    elements.previous.addEventListener("click", () => {
      this.#offsets.pop();
      this.#load();
    });
    elements.next.addEventListener("click", () => {
      this.#offsets.push(this.#data.next_offset);
      this.#load();
    });
    elements.delete.addEventListener("click", () => this.#submit(true));
    elements.form.addEventListener("submit", (event) => {
      event.preventDefault();
      this.#submit(false);
    });
  }

  #t(de, en) {
    return this.#session.language.startsWith("de") ? de : en;
  }

  async showDialog(params) {
    if (this.#saving) return;
    this.#session = params;
    this.#offsets = [0];
    const elements = this.#elements;
    const activity = params.kind === "activity";
    const labels = {
      heading: activity ? this.#t("Aktivitäten korrigieren", "Correct activities")
        : this.#t("Gewichtsmessung löschen", "Delete a weigh-in"),
      "record-label": activity ? this.#t("Aktivität", "Activity") : this.#t("Messung", "Weigh-in"),
      "timestamp-label": this.#t("Zeitpunkt (Home-Assistant-Zeitzone)", "Time (Home Assistant time zone)"),
      "duration-label": this.#t("Dauer (Minuten)", "Duration (minutes)"),
      "notes-label": this.#t("Notiz", "Note"),
      previous: this.#t("Neuere Einträge", "Newer entries"),
      next: this.#t("Ältere Einträge", "Older entries"),
      cancel: this.#t("Schließen", "Close"),
      delete: this.#t("Löschen", "Delete"),
      save: this.#t("Speichern", "Save"),
      pet: "",
    };
    for (const [id, label] of Object.entries(labels)) elements[id].textContent = label;
    queueMicrotask(() => {
      if (this.#session === params && this.isConnected && !elements.dialog.open) elements.dialog.showModal();
    });
    await this.#load();
  }

  closeDialog() {
    if (this.#saving) return false;
    this.#session = undefined;
    this.#elements.dialog.close();
    return true;
  }

  #message(text, error = false) {
    const element = this.#elements.message;
    element.textContent = text;
    element.hidden = !text;
    element.setAttribute("role", error ? "alert" : "status");
  }

  #label(record) {
    const date = record.time.slice(0, 10);
    const time = record.time.slice(11, 19);
    const index = this.#session.language.startsWith("de") ? 0 : 1;
    const name = this.#session.kind === "weight"
      ? `${record.weight} ${record.unit}`
      : record.name || activityTypes[record.type]?.[index] || record.type;
    return `${date} ${time} · ${name}`;
  }

  async #load(errorMessage = "") {
    const { form, record, previous, next, pet, save, delete: remove } = this.#elements;
    const session = this.#session;
    this.#data = undefined;
    form.hidden = save.hidden = remove.hidden = true;
    this.#message(errorMessage || this.#t("Einträge werden geladen…", "Loading entries…"), Boolean(errorMessage));
    try {
      const data = await this.hass.callWS({
        type: "einvault/correction_records", device_id: session.deviceId,
        kind: session.kind, offset: this.#offsets.at(-1),
      });
      if (this.#session !== session) return;
      this.#data = data;
      pet.textContent = data.name;
      if (!data.operations.length) {
        this.#message(this.#t(
          "Diese EinVault-Instanz bietet dafür keinen API-Endpunkt an.",
          "This EinVault instance does not provide an API endpoint for this.",
        ));
        return;
      }
      record.replaceChildren(
        new Option(this.#t("Eintrag auswählen", "Select an entry"), ""),
        ...data.records.map(item => new Option(this.#label(item), item.id)),
      );
      previous.disabled = this.#offsets.length === 1;
      next.disabled = data.next_offset === null;
      form.hidden = false;
      this.#selectRecord();
      this.#message(errorMessage || (data.records.length ? "" : this.#t(
        "Auf dieser Seite sind keine Einträge vorhanden.", "There are no entries on this page.",
      )), Boolean(errorMessage));
    } catch (error) {
      if (this.#session === session) {
        this.#message([errorMessage, error.message || String(error)].filter(Boolean).join(" "), true);
      }
    }
  }

  #selectRecord() {
    const elements = this.#elements;
    const item = this.#data.records.find(row => row.id === elements.record.value);
    const editable = Boolean(item && this.#data.operations.includes("update_activity"));
    elements.save.hidden = !editable;
    elements.delete.hidden = !item || !this.#data.operations.some(action => action.startsWith("delete_"));
    elements["timestamp-field"].hidden = elements["notes-field"].hidden = !editable;
    elements["duration-field"].hidden = !editable || !item.has_duration;
    elements.timestamp.required = editable;
    elements.timestamp.disabled = !editable;
    elements.duration.disabled = !editable || !item.has_duration;
    elements["record-detail"].hidden = !item;
    elements["record-detail"].textContent = item ? [
      this.#label(item),
      item.duration_minutes != null ? `${item.duration_minutes} min` : null,
      item.subtypes?.map(subtype => subtypeLabels[subtype]?.[this.#session.language.startsWith("de") ? 0 : 1] || subtype).join(", "),
      item.notes,
    ].filter(Boolean).join("\n") : "";
    elements.timestamp.value = item?.time.slice(0, 19) ?? "";
    elements.duration.value = item?.duration_minutes ?? "";
    elements.notes.value = item?.notes ?? "";
    if (item) item.displayTime = elements.timestamp.value;
  }

  async #submit(deleting) {
    const elements = this.#elements;
    const item = this.#data?.records.find(row => row.id === elements.record.value);
    if (!item || this.#saving) return;
    const kind = this.#session.kind;
    const action = deleting ? `delete_${kind}` : "update_activity";
    if (!this.#data.operations.includes(action)) return;
    const data = {
      device_id: this.#session.deviceId, record_id: item.id, offset: this.#offsets.at(-1),
    };
    if (deleting) {
      const prompt = this.#t("Diesen Eintrag in EinVault endgültig löschen?", "Permanently delete this entry in EinVault?");
      if (!window.confirm(`${prompt}\n\n${this.#data.name}\n${elements["record-detail"].textContent}`)) return;
    } else {
      if (!elements.form.reportValidity()) return;
      if (elements.timestamp.value && elements.timestamp.value !== item.displayTime) {
        data.timestamp = elements.timestamp.value;
      }
      if (elements.notes.value !== (item.notes ?? "")) data.notes = elements.notes.value || null;
      const duration = elements.duration.value === "" ? null : Number(elements.duration.value);
      if (item.has_duration && duration !== item.duration_minutes) data.duration_minutes = duration;
      if (Object.keys(data).length === 3) {
        this.#message(this.#t("Es gibt keine Änderungen.", "There are no changes."));
        return;
      }
    }
    this.#saving = true;
    elements.form.inert = true;
    elements.cancel.disabled = elements.save.disabled = elements.delete.disabled = true;
    this.#message("");
    try {
      await this.hass.callService("einvault", action, data);
      elements.dialog.close();
    } catch (error) {
      const message = error.message || String(error);
      if (deleting) await this.#load(message);
      else this.#message(message, true);
    } finally {
      this.#saving = false;
      elements.form.inert = false;
      elements.cancel.disabled = elements.save.disabled = elements.delete.disabled = false;
    }
  }
}

customElements.define("einvault-correction-dialog", EinVaultCorrectionDialog);
