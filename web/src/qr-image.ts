import { useEffect, useState } from "react";
import qrcode from "qrcode-generator";

// Local rendering only. Blob images work with the web server's image policy.
export function useQrImage(text: string) {
  const [image, setImage] = useState<{text: string; url: string}>();
  useEffect(() => {
    if (!text) { setImage(undefined); return; }
    const qr = qrcode(0, "M");
    qr.addData(text);
    qr.make();
    const bytes = Uint8Array.from(atob(qr.createDataURL(5, 20).split(",")[1]), c => c.charCodeAt(0));
    const url = URL.createObjectURL(new Blob([bytes], {type:"image/gif"}));
    setImage({text, url});
    return () => URL.revokeObjectURL(url);
  }, [text]);
  return image?.text === text ? image.url : undefined;
}
