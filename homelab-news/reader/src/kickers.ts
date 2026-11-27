/** Classic section kicker cycles, shared by edition and wire article blocks. */

/** Kicker cycles per section (mirrors templates.py). */
const SECTION_KICKERS: Record<string, string[]> = {
  "City Hall": ["Report", "Update", "Bulletin", "Dispatch"],
  "Public Safety": ["Alert", "Incident", "Report", "Advisory"],
  Weather: ["Reading", "Update", "Status", "Monitor"],
  "City Archives": ["Report", "Status", "Update", "Audit"],
  "Arts & Entertainment": ["Review", "Update", "Report", "Feature"],
  "Public Works": ["Update", "Status", "Report", "Notice"],
};

const DEFAULT_KICKERS = ["Report", "Update", "Bulletin", "Notice"];

/** Cycle the kicker for ARTICLE index within its section block. */
export function sectionKicker(section: string, index: number): string {
  const cycle = SECTION_KICKERS[section] ?? DEFAULT_KICKERS;
  return cycle[index % cycle.length];
}
