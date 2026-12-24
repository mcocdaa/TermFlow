/**
 * Returns true while a CJK/IME composition session is active so Enter/Escape
 * confirmation strokes never prematurely submit or cancel inline editors.
 */
export function isImeComposing(event: KeyboardEvent): boolean {
  return event.isComposing || event.keyCode === 229
}
