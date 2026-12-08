// On-screen keyboard for the search (controller text input). No DOM: layout and editing rules,
// tested with node --test. The page renders KEY_ROWS as buttons and feeds presses to applyKey.

/** German QWERTZ rows; every row has 11 keys so the D-pad moves in straight columns. */
export const KEY_ROWS = [
  ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "ß"],
  ["Q", "W", "E", "R", "T", "Z", "U", "I", "O", "P", "Ü"],
  ["A", "S", "D", "F", "G", "H", "J", "K", "L", "Ö", "Ä"],
  ["Y", "X", "C", "V", "B", "N", "M", "-", "'", ":", "&"],
];

/** Special keys in the last row: [key, label]. */
export const SPECIAL_KEYS = [
  ["space", "Leerzeichen"],
  ["backspace", "Löschen"],
  ["clear", "Leeren"],
  ["done", "Fertig"],
];

export const MAX_LENGTH = 200;

/**
 * Letters start a word in upper case and continue in lower case ("Der Pate"), like a phone
 * keyboard. ß has no upper case form in titles and stays as it is.
 */
export function typedChar(value, key) {
  if (key.length !== 1) return "";
  const startOfWord = value === "" || /[\s\-:&]$/.test(value);
  return startOfWord ? key.toLocaleUpperCase("de-DE").replace("SS", "ß") : key.toLocaleLowerCase("de-DE");
}

/**
 * New input value after pressing `key` on the on-screen keyboard.
 * @returns {{value: string, done: boolean}}
 */
export function applyKey(value, key) {
  const text = String(value ?? "");
  if (key === "done") return { value: text, done: true };
  if (key === "clear") return { value: "", done: false };
  if (key === "backspace") return { value: [...text].slice(0, -1).join(""), done: false };
  if (key === "space") {
    if (text === "" || text.endsWith(" ")) return { value: text, done: false };
    return { value: (text + " ").slice(0, MAX_LENGTH), done: false };
  }
  const char = typedChar(text, key);
  if (!char || text.length >= MAX_LENGTH) return { value: text, done: false };
  return { value: text + char, done: false };
}

/** Controller buttons that act as keys while the keyboard is open (X, Y, Start). */
export const PAD_KEYS = { x: "backspace", y: "space", start: "done" };
