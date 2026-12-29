import { describe, it, expect } from "vitest";
import { authFromHeaders, headersFromAuth } from "@/helpers/feed-auth";

const MASK = "********";
const auth = (header_name, header_value, type = "header") => ({
  type,
  header_name,
  header_value,
});

describe("authFromHeaders", () => {
  it("shows a saved feed's header", () => {
    expect(authFromHeaders({ "X-Key": MASK })).toEqual(auth("X-Key", MASK));
  });

  it("starts without authentication when there is none", () => {
    const none = auth("Authorization", "", "none");
    expect(authFromHeaders({})).toEqual(none);
    expect(authFromHeaders(null)).toEqual(none);
  });
});

describe("headersFromAuth", () => {
  const saved = { "X-Key": MASK, "X-Client": MASK };

  it("sets a new feed's header", () => {
    expect(headersFromAuth(auth("X-Key", "new"), {})).toEqual({
      "X-Key": "new",
    });
    expect(headersFromAuth(auth("X-Key", ""), {})).toEqual({});
  });

  it("replaces the secret and leaves other headers alone", () => {
    expect(headersFromAuth(auth("X-Key", "new"), saved)).toEqual({
      "X-Key": "new",
      "X-Client": MASK,
    });
  });

  it("keeps the stored secret when the field is emptied", () => {
    expect(headersFromAuth(auth("X-Key", ""), saved)).toEqual(saved);
  });

  it("removes the headers without authentication", () => {
    expect(headersFromAuth(auth("X-Key", MASK, "none"), saved)).toEqual({});
  });
});
