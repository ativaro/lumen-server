import type { CSSProperties } from "react";
import { AppIcon } from "./app-icon";

/** One decorative mark; the adjacent status remains available to assistive tech. */
export function LumenHalo({ active = false, size = 24 }: { active?: boolean; size?: number }) {
  return <span className={"lumen-halo" + (active ? " is-thinking" : "")} style={{ "--halo-size": `${size}px` } as CSSProperties} aria-hidden="true"><AppIcon name="mark" size={size}/></span>;
}
