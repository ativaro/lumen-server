/** Branding CSS selects the web SVG family; labels belong to the surrounding control. */
export function AppIcon({ name, size = 32 }: { name: string; size?: number }) {
  return <img className="lumen-app-icon" src={`/app-icons/lumen-${name}.png`} width={size} height={size} alt="" aria-hidden="true" />;
}
