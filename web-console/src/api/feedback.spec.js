import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api", () => ({ request: vi.fn() }));

import { request } from "../api";
import { deleteMessageFeedback, setMessageFeedback } from "./feedback";

beforeEach(() => {
  vi.clearAllMocks();
  request.mockResolvedValue({});
});

describe("feedback API", () => {
  it("PUTs rating and trimmed comment to the message feedback endpoint", async () => {
    await setMessageFeedback("chat", "s-1", 42, "down", "  不准确  ");

    expect(request).toHaveBeenCalledWith(
      "/api/agents/chat/chat/s-1/messages/42/feedback",
      { method: "PUT", body: { rating: "down", comment: "不准确" } }
    );
  });

  it("sends null comment for blank or missing comments", async () => {
    await setMessageFeedback("resume", "s/2", "7", "up", "   ");

    expect(request).toHaveBeenCalledWith(
      "/api/agents/resume/chat/s%2F2/messages/7/feedback",
      { method: "PUT", body: { rating: "up", comment: null } }
    );
  });

  it("DELETEs the feedback endpoint", async () => {
    await deleteMessageFeedback("chat", "s-1", 42);

    expect(request).toHaveBeenCalledWith(
      "/api/agents/chat/chat/s-1/messages/42/feedback",
      { method: "DELETE" }
    );
  });
});
