// 🟢 high / 🟡 check me / 🔴 guess.
//
// §2.2 hangs real behaviour off these: yellow and red sections auto-expand, green ones
// collapse, so the human reviews only what the agent was unsure about. The badge is the
// visible half of that rule.
//
// Null renders nothing at all — a mapping nobody has expressed an opinion about (every
// field is null until the draft agent lands) should not wear a badge that implies one.

import type { Confidence } from '../../lib/types';

const FACES: Record<Confidence, { glyph: string; label: string }> = {
  high: { glyph: '🟢', label: 'high confidence' },
  med: { glyph: '🟡', label: 'check me' },
  low: { glyph: '🔴', label: 'a guess' },
};

export function ConfidenceBadge({ confidence }: { confidence: Confidence | null }) {
  if (!confidence) return null;
  const face = FACES[confidence];
  return (
    <span className="confidence" title={face.label} aria-label={face.label}>
      {face.glyph}
    </span>
  );
}

export default ConfidenceBadge;
