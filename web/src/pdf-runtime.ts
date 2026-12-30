// The legacy build brings along what it needs in browsers of the last few years; the other one only draws in the newest ones.
import { getDocument, GlobalWorkerOptions } from "pdfjs-dist/legacy/build/pdf.mjs";
import worker from "pdfjs-dist/legacy/build/pdf.worker.min.mjs?url";
GlobalWorkerOptions.workerSrc=worker;
export {getDocument};
