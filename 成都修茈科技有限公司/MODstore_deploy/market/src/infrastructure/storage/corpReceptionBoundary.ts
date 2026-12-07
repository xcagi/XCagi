/** Rotation separates public conversations across login, logout and account replacement.
 * Only this random marker is shared across tabs. Conversation text stays in sessionStorage.
 */
export const RECEPTION_OWNER_KEY = 'xc_corp_reception_owner'
export const RECEPTION_SESSION_KEY = 'xc_corp_reception_session_v1'

export function invalidateCorpReceptionOwner(): void {
  try {
    if (localStorage.getItem(RECEPTION_OWNER_KEY) === null) return
    localStorage.removeItem(RECEPTION_OWNER_KEY)
    sessionStorage.removeItem(RECEPTION_SESSION_KEY)
    window.dispatchEvent(new Event(RECEPTION_OWNER_KEY))
  } catch {
    // Browser storage is optional for public chat.
  }
}
