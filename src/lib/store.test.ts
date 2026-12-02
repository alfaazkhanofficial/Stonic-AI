import { describe, it, expect, beforeEach } from "vitest";
import { LOOKS } from "./orb";
describe("renderer state derivation", () => {
  let handlers: any = {};
  beforeEach(async () => {
    handlers = {}; (globalThis as any).window = (globalThis as any).window || globalThis;
    (window as any).stonic = { onEvent: (f: any) => (handlers.event = f), onService: (f: any) => (handlers.service = f), onShortcut: () => {}, onEmergencyStop: () => {}, info: () => Promise.resolve({ service: "starting" }), api: () => Promise.resolve({ status: 0, data: {} }) };
  });
  it("agent state comes only from backend events", async () => {
    const { initBridge, store } = await import("./store"); initBridge();
    expect(store.get().agent.state).toBe("STOPPED");
    handlers.event({ type: "agent.state_changed", payload: { from: "STOPPED", to: "LISTENING", reason: null, voice_active: true } });
    expect(store.get().agent.state).toBe("LISTENING"); expect(store.get().agent.can_stop).toBe(true);
  });
  it("streams chat deltas into one message", async () => {
    const { initBridge, store } = await import("./store"); initBridge(); store.set({ messages: [], conversationId: null });
    handlers.event({ type: "chat.delta", payload: { message_id: "m1", delta: "Hel", conversation_id: "c" } }); handlers.event({ type: "chat.delta", payload: { message_id: "m1", delta: "lo", conversation_id: "c" } });
    expect(store.get().messages).toHaveLength(1); expect(store.get().messages[0].content).toBe("Hello");
  });
  it("stopped orb is colourless and motionless", () => { const l = LOOKS.STOPPED; expect(l.speed).toBe(0); expect(l.react).toBe(0); expect(l.colour).toBe(false); expect(LOOKS.LISTENING.react).toBeGreaterThan(0); });
});
