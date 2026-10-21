/** Use the web SVG family directly; labels belong to the surrounding control. */
export function AppIcon({ name, size = 32 }: { name: string; size?: number }) {
  return <img className="lumen-app-icon" src={`/app-icons/web/lumen-${name}.svg?v=halo-20261022`} width={size} height={size} alt="" aria-hidden="true" />;
}
