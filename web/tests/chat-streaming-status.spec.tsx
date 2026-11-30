import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import type {
  StreamEvent,
  StreamEventType,
} from "@/features/chat/model/protocol";
import { StreamingStatus } from "@/features/chat/trace";
import { initI18n } from "@/i18n/init";

initI18n("en");

afterEach(cleanup);

const event = (
  type: StreamEventType,
  overrides: Partial<StreamEvent> = {},
): StreamEvent => ({
  type,
  source: "chat",
  stage: "exploring",
  content: "",
  metadata: {},
  timestamp: Date.now() / 1000,
  ...overrides,
});

describe("chat activity status", () => {
  it("keeps answer streaming inside the existing exploration surface", () => {
    const events = [
      {
        type: "content",
        stage: "responding",
        content: "Partial answer",
        timestamp: Date.now() / 1000,
      },
    ].map(({ type, ...overrides }) => event(type as StreamEventType, overrides));

    render(
      <StreamingStatus
        events={events}
        isStreaming
        content="Partial answer"
      />,
    );

    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("DeepTutor Exploring");
    expect(status).not.toHaveTextContent("Responding");
  });

  it("keeps the row on a finished turn that produced only a trace", () => {
    // A turn can run tools and end without a user-facing answer (a rejected
    // capability finish, for one). The row is the only way to open that
    // trace, so hiding it makes the whole turn look like it never ran.
    const events = [
      {
        type: "tool_call",
        stage: "exploring",
        content: "",
        timestamp: Date.now() / 1000,
      },
      {
        type: "done",
        content: "",
        metadata: { status: "completed" },
        timestamp: Date.now() / 1000,
      },
    ].map(({ type, ...overrides }) => event(type as StreamEventType, overrides));

    render(
      <StreamingStatus
        events={events}
        isStreaming={false}
        content=""
        expandable
        expanded={false}
        onToggle={() => {}}
      />,
    );

    // Expandable rows render as the disclosure button rather than a status
    // region, and carry the settled label.
    expect(screen.getByRole("button")).toHaveTextContent(
      "This task is complete. You can start a new task.",
    );
  });

  it("does not call a turn waiting for a clarification a completed task", () => {
    const events = [
      {
        type: "tool_result",
        stage: "exploring",
        content: "Which browser should I check?",
        turn_id: "turn-1",
        metadata: {
          tool: "ask_user",
          tool_call_id: "ask-1",
          tool_metadata: {
            ask_user: { questions: [{ prompt: "Which browser should I check?" }] },
          },
        },
        timestamp: Date.now() / 1000,
      },
    ].map(({ type, ...overrides }) => event(type as StreamEventType, overrides));

    render(
      <StreamingStatus
        events={events}
        isStreaming={false}
        content="Which browser should I check?"
      />,
    );

    expect(screen.getByRole("status")).toHaveTextContent(
      "Waiting for your answer to continue",
    );
    expect(screen.getByRole("status")).not.toHaveTextContent("task is complete");
  });

  it("does not call a failed turn a completed task", () => {
    const events = [
      {
        type: "content",
        stage: "responding",
        content: "The build failed.",
        timestamp: Date.now() / 1000,
      },
      {
        type: "error",
        source: "transport",
        stage: "",
        content: "Build exited with status 1",
        metadata: { turn_terminal: true, status: "failed" },
        timestamp: Date.now() / 1000,
      },
    ].map(({ type, ...overrides }) => event(type as StreamEventType, overrides));

    render(
      <StreamingStatus events={events} isStreaming={false} content="The build failed." />,
    );

    expect(screen.getByRole("status")).toHaveTextContent(
      "Task did not complete. See the error and next step",
    );
    expect(screen.getByRole("status")).not.toHaveTextContent("task is complete");
  });

  it("does not infer completion from a paused transport without a done event", () => {
    render(
      <StreamingStatus
        events={[event("content", { content: "Work in progress" })]}
        isStreaming={false}
        content="Work in progress"
      />,
    );

    expect(screen.getByRole("status")).toHaveTextContent(
      "Task paused. Continue when you are ready",
    );
    expect(screen.getByRole("status")).not.toHaveTextContent("task is complete");
  });

  it("prefers explicit paused and cancelled statuses over completion", () => {
    for (const status of ["paused", "cancelled"]) {
      const { rerender, unmount } = render(
        <StreamingStatus
          events={[event("done", { metadata: { status } })]}
          isStreaming={false}
          content="Stopped for now"
        />,
      );
      expect(screen.getByRole("status")).toHaveTextContent("Task paused");
      expect(screen.getByRole("status")).not.toHaveTextContent("task is complete");
      rerender(<></>);
      unmount();
    }
  });

  it("prioritizes a terminal error over an older unanswered question", () => {
    const events = [
      {
        type: "tool_result",
        content: "Which browser?",
        metadata: {
          tool: "ask_user",
          tool_call_id: "ask-1",
          tool_metadata: { ask_user: { questions: [{ prompt: "Which browser?" }] } },
        },
      },
      {
        type: "error",
        content: "The worker was lost.",
        metadata: { turn_terminal: true, status: "failed" },
      },
    ].map(({ type, ...overrides }) => event(type as StreamEventType, overrides));
    render(
      <StreamingStatus events={events} isStreaming={false} content="The worker was lost." />,
    );
    expect(screen.getByRole("status")).toHaveTextContent("Task did not complete");
    expect(screen.getByRole("status")).not.toHaveTextContent("Waiting for your answer");
  });

  it("shows the opaque reasoning-progress status until action starts", () => {
    const events = [
      {
        type: "progress",
        source: "chat",
        stage: "responding",
        content: "The model is still reasoning; it has not produced an answer or tool action yet.",
        metadata: {
          trace_kind: "reasoning_progress",
          call_id: "call-1",
          reasoning_chars: 120,
          elapsed_s: 15,
        },
        timestamp: Date.now() / 1000,
      },
    ].map(({ type, ...overrides }) => event(type as StreamEventType, overrides));

    const { rerender } = render(
      <StreamingStatus events={events} isStreaming content="" />,
    );

    expect(screen.getByRole("status")).toHaveTextContent(
      "Still reasoning before acting",
    );

    rerender(
      <StreamingStatus
        events={[
          ...events,
          {
            type: "content",
            source: "chat",
            stage: "responding",
            content: "Acting now",
            timestamp: Date.now() / 1000,
          },
        ] as StreamEvent[]}
        isStreaming
        content="Acting now"
      />,
    );
    expect(screen.getByRole("status")).toHaveTextContent("DeepTutor Exploring");
  });
});
