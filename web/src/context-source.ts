import { api } from "./api";
import type { Attachment } from "./context-picker";

export type SourceCapability = Pick<Attachment, "id" | "kind" | "revision" | "mode"> & {
  title: string;
  supported: boolean;
  inspectable?: boolean;
  readable: null;
  format: string;
  limits: { bytes?: number; characters: number; pages?: number | null };
  reason: string;
};

export function sourceCapability(ref: Attachment, signal?: AbortSignal): Promise<SourceCapability> {
  const { id, kind, revision, mode } = ref;
  return api("/context/capability", { id, kind, revision, mode }, "POST", signal);
}
