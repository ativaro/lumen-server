// The window over everything else that some browsers have (document picture in picture), made to look like this page.
type Pip = { requestWindow(size: { width: number; height: number }): Promise<Window> };

export const floatingWindow = () => (window as unknown as { documentPictureInPicture?: Pip }).documentPictureInPicture;

export async function openSmall(title: string) {
  const view = await floatingWindow()!.requestWindow({ width: 360, height: 320 });
  const root = document.documentElement, into = view.document;
  for (const { name, value } of root.attributes) if (name !== "style") into.documentElement.setAttribute(name, value);
  into.documentElement.style.cssText = root.style.cssText;
  into.title = title;
  // Linked as they are: the page's content policy lets no copied rules into a <style>.
  for (const sheet of document.querySelectorAll<HTMLLinkElement | HTMLStyleElement>("link[rel=stylesheet], style")) {
    const copy = into.importNode(sheet, true);
    if (sheet instanceof HTMLLinkElement) (copy as HTMLLinkElement).href = sheet.href;
    into.head.append(copy);
  }
  return view;
}
