import type { CSSProperties } from "react";
import "./app-icon.css";

/** Launcher artwork keeps its tile; controls inherit the theme's symbol colors. */
export function AppIcon({ name, size = 32, variant = "symbol" }: { name: string; size?: number; variant?: "symbol" | "app" }) {
  if (variant === "app") return <img className="lumen-app-icon" src={`/app-icons/web/lumen-${name}.svg?v=halo-20261022`} width={size} height={size} alt="" aria-hidden="true" />;
  return <span className="lumen-app-icon lumen-symbol" aria-hidden="true" style={{
    width: size, height: size, "--symbol-glyph": `url("/app-icons/ui/lumen-${encodeURIComponent(name)}.svg")`,
  } as CSSProperties} />;
}
