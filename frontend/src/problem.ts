/**
 * The message a failed request surfaces in the UI: the Problem document's
 * `detail` when the error response carries one, the status line otherwise.
 * Every failed read — the entity list, an entity's contents, a note body —
 * shows the server's own explanation whenever the documented problem+json
 * shape provides it (docs/openapi.yaml, `Problem`).
 */
export function problemMessage(text: string, status: number): string {
  try {
    const parsed: unknown = JSON.parse(text)
    if (
      typeof parsed === 'object' &&
      parsed !== null &&
      typeof (parsed as { detail?: unknown }).detail === 'string' &&
      (parsed as { detail: string }).detail !== ''
    ) {
      return (parsed as { detail: string }).detail
    }
  } catch {
    // Not a Problem document; fall back to the status line.
  }
  return `Request failed with HTTP ${status}.`
}
