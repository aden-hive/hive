/**
 * A queen bubble's id must not depend on how much history the replay saw.
 *
 * On a revisit the transcript is built by two replays with separate state:
 * the live one (the newest 500-event page, then the SSE ring buffer, which
 * reaches further back than that page) and the older-page one (everything
 * before the page, replayed fresh). A reply both of them cover must get the
 * same id, or the page's id-based merge keeps both copies. The steer segment
 * used to count every user message the state had ever seen, so the live copy
 * (which missed the earlier messages) and the older copy got different ids —
 * the duplicated reply seen in a colony.
 */
import { describe, it, expect } from "vitest";
import { replayEventsToMessages, replayOlderEvents } from "./chat-helpers";
import type { AgentEvent, ChatMessage } from "@/api/types";

const at = (s: number) => new Date(Date.UTC(2026, 0, 1, 0, 0, s)).toISOString();

function ev(type: string, s: number, data: Record<string, unknown>): AgentEvent {
  return {
    type: type as AgentEvent["type"],
    stream_id: "queen",
    node_id: "queen",
    execution_id: "exec1",
    data,
    timestamp: at(s),
    correlation_id: null,
    colony_id: null,
    seq: s,
  };
}

const commit = (s: number, cseq: number) => ev("client_input_committed", s, { seq: cseq });
const delta = (s: number, iteration: number, text: string, inner_turn = 0) =>
  ev("client_output_delta", s, { snapshot: text, iteration, inner_turn });

const queenText = (msgs: ChatMessage[]) =>
  msgs.filter((m) => m.role === "queen" && !m.type && m.content.trim());

// Three exchanges, then a fourth iteration the user steers mid-way.
const events: AgentEvent[] = [
  commit(1, 1),
  delta(2, 1, "first reply"),
  commit(10, 3),
  delta(11, 2, "second reply"),
  commit(20, 5),
  delta(21, 3, "Done! I set a 10-minute watch"),
  commit(30, 7),
  delta(31, 4, "Pulling the taco spots"),
  commit(35, 9), // mid-iteration steer
  delta(39, 4, "Ramen it is", 3),
];

describe("queen bubble ids are independent of the replay window", () => {
  it("gives a reply the same id whether or not earlier user messages were replayed", () => {
    const full = queenText(replayEventsToMessages(events, "t"));
    // The live state after a revisit: it starts at a later user message and
    // never saw commits 1 and 3.
    const windowed = queenText(replayEventsToMessages(events.slice(4), "t"));

    const id = (msgs: ChatMessage[], text: string) => msgs.find((m) => m.content.includes(text))?.id;
    for (const text of ["Done! I set", "taco", "Ramen it is"]) {
      expect(id(windowed, text)).toBeDefined();
      expect(id(windowed, text)).toBe(id(full, text));
    }
  });

  it("shows one bubble when the older page and the live state both cover a reply", () => {
    // Older page: everything up to and including the iteration-3 reply.
    const older = replayOlderEvents(events.slice(0, 6), "t", undefined);
    // Live: the tail page plus a ring buffer reaching back to commit 5.
    const live = replayEventsToMessages(events.slice(4), "t");
    // colony-chat / queen-dm combinedMessages: drop older ids already live.
    const liveIds = new Set(live.map((m) => m.id));
    const combined = [...older.filter((m) => !liveIds.has(m.id)), ...live];

    expect(queenText(combined).filter((m) => m.content.includes("Done! I set"))).toHaveLength(1);
  });

  it("still splits an iteration at a mid-iteration steer", () => {
    const bubbles = queenText(replayEventsToMessages(events, "t"));
    const taco = bubbles.find((m) => m.content.includes("taco"));
    const ramen = bubbles.find((m) => m.content.includes("Ramen it is"));
    expect(taco?.id).toMatch(/-4-s0$/);
    expect(ramen?.id).toMatch(/-4-s1$/);
  });
});
