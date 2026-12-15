export interface Insertion {
  before: string
  after: string
}

// Only replace the previous suggestion while the draft still matches our insertion.
export function insertSuggestion(draft: string, value: string, previous?: Insertion): Insertion {
  const before = draft === previous?.after ? previous.before : draft
  const after = !before || before.trim() === value ? value : before + (before.endsWith('\n') ? '' : '\n') + value
  return { before, after }
}
