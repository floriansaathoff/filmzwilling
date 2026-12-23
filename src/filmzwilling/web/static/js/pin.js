// PIN entry without DOM: collects four digits, asks twice for a new PIN. Tested with node --test.

export const PIN_LENGTH = 4;
/** Keypad layout, three columns; "back" leaves, "delete" removes one digit. */
export const PIN_KEYS = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "back", "0", "delete"];

export class PinEntry {
  /** @param {{confirm?: boolean}} options confirm: a new PIN has to be typed twice */
  constructor({ confirm = false } = {}) {
    this.confirm = confirm;
    this.digits = "";
    this.first = null;
  }

  get repeating() {
    return this.first !== null;
  }

  /**
   * @returns {{type: "typed"|"ignored"|"repeat"|"mismatch"|"leave"} | {type: "done", pin: string}}
   */
  press(key) {
    if (key === "back") return { type: "leave" };
    if (key === "delete") {
      if (!this.digits) return { type: "ignored" };
      this.digits = this.digits.slice(0, -1);
      return { type: "typed" };
    }
    if (!/^[0-9]$/.test(key) || this.digits.length >= PIN_LENGTH) return { type: "ignored" };
    this.digits += key;
    if (this.digits.length < PIN_LENGTH) return { type: "typed" };
    const pin = this.digits;
    if (!this.confirm) return { type: "done", pin };
    this.digits = "";
    if (this.first === null) {
      this.first = pin;
      return { type: "repeat" };
    }
    const same = this.first === pin;
    this.first = null;
    return same ? { type: "done", pin } : { type: "mismatch" };
  }

  reset() {
    this.digits = "";
    this.first = null;
  }
}
