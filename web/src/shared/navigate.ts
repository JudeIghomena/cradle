/** Full page navigation; one place, so tests can observe it (jsdom's location.assign cannot be spied on). */
export function navigate(url: string): void {
  window.location.assign(url);
}
