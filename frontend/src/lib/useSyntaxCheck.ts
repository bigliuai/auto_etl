// Debounced DuckDB syntax check against POST /mappings/check.
//
// Debounced because the check is a real DuckDB bind on the server and a keystroke is
// not a question — "UPPER(memb" is not wrong, it is unfinished, and flashing red at
// someone mid-word trains them to ignore the badge.
//
// Every response carries the request it answered, so a slow check for an old string
// cannot overwrite a fast one for the current string. Without that, backspacing fast
// enough shows the verdict for text that is no longer in the box.

import { useEffect, useRef, useState } from 'react';
import { schemas } from './api';
import type { CheckResult } from './types';

const DEBOUNCE_MS = 400;

export function useSyntaxCheck(
  schemaId: number,
  expression: string,
  kind: 'mapping' | 'precondition' = 'mapping',
): { result: CheckResult | null; checking: boolean } {
  const [result, setResult] = useState<CheckResult | null>(null);
  const [checking, setChecking] = useState(false);
  const latest = useRef(expression);

  useEffect(() => {
    latest.current = expression;

    if (!expression.trim()) {
      setResult(null);
      setChecking(false);
      return;
    }

    setChecking(true);
    const timer = setTimeout(async () => {
      try {
        const answer = await schemas.check(schemaId, expression, kind);
        if (latest.current === expression) setResult(answer);
      } catch {
        // A failed request is not a failed expression. Saying nothing beats claiming
        // the SQL is broken because the network was.
        if (latest.current === expression) setResult(null);
      } finally {
        if (latest.current === expression) setChecking(false);
      }
    }, DEBOUNCE_MS);

    return () => clearTimeout(timer);
  }, [schemaId, expression, kind]);

  return { result, checking };
}

export default useSyntaxCheck;
