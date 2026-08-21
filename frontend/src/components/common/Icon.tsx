// The three row controls, as icons rather than emoji.
//
// Emoji stay everywhere they are *content* — the confidence badges §2.2 specifies
// (🟢🟡🔴) and the feed's object glyphs. These three are different: they are buttons,
// and a button's colour is its state. .icon-btn already says hover is --text, danger
// hover is --danger and disabled is dim, and none of that reached a 🗑 — macOS renders
// it from the colour emoji font whatever presentation selector you ask for. Drawn in
// currentColor, the rules finally apply.

interface Props {
  name: 'view' | 'edit' | 'delete';
  size?: number;
}

const PATHS: Record<Props['name'], JSX.Element> = {
  view: (
    <>
      <path d="M1.5 8s2.4-4.3 6.5-4.3S14.5 8 14.5 8s-2.4 4.3-6.5 4.3S1.5 8 1.5 8Z" />
      <circle cx="8" cy="8" r="1.9" />
    </>
  ),
  edit: (
    <>
      <path d="m11.1 2.4 2.5 2.5-8 8-3.1.6.6-3.1 8-8Z" />
      <path d="m9.7 3.8 2.5 2.5" />
    </>
  ),
  delete: (
    <>
      <path d="M2.8 4.2h10.4M6.1 4.2V2.8h3.8v1.4" />
      <path d="m4.2 4.2.6 8.4a1 1 0 0 0 1 .9h4.4a1 1 0 0 0 1-.9l.6-8.4" />
      <path d="M6.7 6.6v4.4M9.3 6.6v4.4" />
    </>
  ),
};

export function Icon({ name, size = 14 }: Props) {
  return (
    <svg
      className="icon"
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.3"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
      focusable="false"
    >
      {PATHS[name]}
    </svg>
  );
}

export default Icon;
