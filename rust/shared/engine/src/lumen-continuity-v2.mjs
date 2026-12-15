// The session instruction already survives compaction in OpenCode 2.
// Only the compaction hook needs the existing Lumen guidance.
import { LumenContinuity } from "../lumen-continuity.mjs";

export default {
  id: "lumen-continuity",
  async setup(ctx) {
    const hooks = await LumenContinuity();
    await ctx.session.hook("compaction", async event => {
      const output = { context: [] };
      await hooks["experimental.session.compacting"]({}, output);
      for (const text of output.context) event.system.push({ type: "text", text });
    });
  },
};
