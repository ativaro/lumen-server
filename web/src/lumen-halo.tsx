/** One decorative mark; the adjacent status remains available to assistive tech. */
export function LumenHalo({ active = false, size = 24 }: { active?: boolean; size?: number }) {
  return <img className={"lumen-halo" + (active ? " is-thinking" : "")} src="/app-icons/web/lumen-mark.svg?v=halo-20261022"
    width={size} height={size} alt="" aria-hidden="true" />;
}
