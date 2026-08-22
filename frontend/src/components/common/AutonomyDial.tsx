// The one global policy control. It lives in the shell rather than a Settings page:
// the next file a person adds is the thing this choice affects, so hiding it behind a
// route would make the product's most consequential default hard to find.

import { useCallback, useEffect, useRef, useState } from 'react';
import { settings } from '../../lib/api';
import { errorToast } from '../../lib/toast';
import { useStore } from '../../store';
import type { AutonomyMode, Settings } from '../../lib/types';

const MODES: Array<{ mode: AutonomyMode; label: string; hint: string }> = [
  { mode: 'manual', label: 'Manual', hint: 'Always wait for a person.' },
  { mode: 'review', label: 'Review-first', hint: 'Draft changes for review.' },
  { mode: 'auto', label: 'Autopilot', hint: 'Apply fixes within the retry budget.' },
];

function retryValue(value: string): number | null {
  // An empty field is an in-progress edit, not a request to set the budget to zero.
  if (!/^\d+$/.test(value)) return null;
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) ? parsed : null;
}

export function AutonomyDial() {
  const pushToast = useStore((state) => state.pushToast);
  const [policy, setPolicy] = useState<Settings | null>(null);
  const [budgetText, setBudgetText] = useState('');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const policyRef = useRef<Settings | null>(null);

  const accept = useCallback((next: Settings) => {
    policyRef.current = next;
    setPolicy(next);
    setBudgetText(String(next.retry_budget));
  }, []);

  useEffect(() => {
    let active = true;
    void settings.get()
      .then((next) => {
        if (active) accept(next);
      })
      .catch((err: unknown) => {
        if (active) pushToast(errorToast('Could not load default policy', err));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, [accept, pushToast]);

  const save = async (patch: { autonomy?: AutonomyMode; retry_budget?: number }) => {
    if (saving) return;
    setSaving(true);
    try {
      accept(await settings.patch(patch));
    } catch (err) {
      // A failed budget save must not leave a typed number looking committed. The
      // server's value remains the source of truth and the error stays visible.
      setBudgetText(String(policyRef.current?.retry_budget ?? ''));
      pushToast(errorToast('Could not update default policy', err));
    } finally {
      setSaving(false);
    }
  };

  const saveBudget = () => {
    const retryBudget = retryValue(budgetText);
    if (retryBudget === null || retryBudget === policy?.retry_budget) {
      setBudgetText(String(policy?.retry_budget ?? ''));
      return;
    }
    void save({ retry_budget: retryBudget });
  };

  if (loading) {
    return <span className="autonomy-dial is-loading" aria-label="Loading default policy" />;
  }

  // Settings failing to load should not break the global nav. The sticky toast names
  // the problem, while this compact retry target makes recovery possible in place.
  if (!policy) {
    return (
      <button className="autonomy-retry" onClick={() => window.location.reload()}>
        Default policy unavailable
      </button>
    );
  }

  return (
    <div className="autonomy-dial" aria-label="Default automation policy">
      <span className="autonomy-label">Automation</span>
      <div className="autonomy-options" role="group" aria-label="Automation mode">
        {MODES.map(({ mode, label, hint }) => (
          <button
            key={mode}
            className={policy.autonomy === mode ? 'autonomy-option is-selected' : 'autonomy-option'}
            disabled={saving}
            title={hint}
            aria-pressed={policy.autonomy === mode}
            onClick={() => void save({ autonomy: mode })}
          >
            {label}
          </button>
        ))}
      </div>
      {/* On a phone the three-button switch crowds out the identity controls. The
          select preserves every mode and its labels in one compact, familiar control. */}
      <select
        className="autonomy-select"
        value={policy.autonomy}
        disabled={saving}
        aria-label="Default automation mode"
        onChange={(event) => void save({ autonomy: event.target.value as AutonomyMode })}
      >
        {MODES.map(({ mode, label }) => <option key={mode} value={mode}>{label}</option>)}
      </select>
      {policy.autonomy === 'auto' && (
        <label className="autonomy-budget">
          <span>Retries</span>
          <input
            type="number"
            min="0"
            step="1"
            inputMode="numeric"
            disabled={saving}
            value={budgetText}
            onChange={(event) => setBudgetText(event.target.value)}
            onBlur={saveBudget}
            onKeyDown={(event) => {
              if (event.key === 'Enter') event.currentTarget.blur();
              if (event.key === 'Escape') {
                setBudgetText(String(policy.retry_budget));
                event.currentTarget.blur();
              }
            }}
            aria-label="Autopilot retries per issue"
          />
        </label>
      )}
    </div>
  );
}

export default AutonomyDial;
