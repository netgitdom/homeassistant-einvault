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
        form[hidden], label[hidden], fieldset[hidden] { display: none; }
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
      <dialog aria-labelledby="heading">
        <h2 id="heading"></h2>
        <p id="pet"></p>
        <div id="message" hidden></div>
        <form id="activity-form">
          <label><span id="activity-label"></span><select id="activity" required></select></label>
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
    const { dialog, activity, save, cancel } = this.#elements;
    this.#elements.heading.textContent = t("Aktivität erfassen", "Log activity");
    this.#elements.pet.textContent = "";
    const form = this.#elements["activity-form"];
    form.reset();
    form.hidden = true;
    save.disabled = true;
    cancel.textContent = t("Abbrechen", "Cancel");
    save.textContent = t("Speichern", "Save");
    this.#elements["activity-label"].textContent = t("Aktivität", "Activity");
    this.#elements["duration-label"].textContent = t("Dauer (Minuten)", "Duration (minutes)");
    this.#elements["subtypes-label"].textContent = t("Untertypen", "Subtypes");
    this.#elements["timestamp-label"].textContent = t("Zeitpunkt (optional)", "Time (optional)");
    this.#elements["notes-label"].textContent = t("Notizen", "Notes");
    this.#elements["dose-label"].textContent = t(
      "Ich habe dieses Medikament bereits gegeben.", "I have already given this medication.",
    );
    this.#showMessage(t("Aktivitäten werden geladen…", "Loading activities…"));
    // The Home Assistant dialog manager attaches the element after showDialog().
    queueMicrotask(() => {
      if (this.#session === params && this.isConnected && !dialog.open) dialog.showModal();
    });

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
    const selected = this.#choices.find(({ value }) => value === activity.value);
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
    save.disabled = !selected;
  }

  async #submit() {
    const { activity, duration, choices, timestamp, notes, save, cancel, dialog } = this.#elements;
    const form = this.#elements["activity-form"];
    const session = this.#session;
    const selected = this.#choices.find(({ value }) => value === activity.value);
    if (!session || this.#pending || !selected || !form.reportValidity()) return;

    const subtypes = [...choices.querySelectorAll("input:checked")].map(({ value }) => value);
    const data = { device_id: session.deviceId };
    if (selected.medicationId) data.medication_id = selected.medicationId;
    else data.type = selected.type;
    if (selected.id) data.custom_activity_id = selected.id;
    if (selected.hasDuration && duration.value) data.duration_minutes = Number(duration.value);
    if (subtypes.length) data.subtypes = subtypes;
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
      const action = selected.medicationId ? "log_medication" : "log_activity";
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
