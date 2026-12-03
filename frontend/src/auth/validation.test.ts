import { describe, expect, it } from "vitest";
import { ApiError, GENERIC_ERROR_MESSAGE } from "../api/errors";
import {
  authErrorMessage,
  serverFieldErrors,
  validateLogin,
  validateSignup,
} from "./validation";

const SIGNUP_MAP = {
  invite_code: "Enter your invite code",
  email: "Enter a valid email address",
  password: "Password must be at least 10 characters", // pragma: allowlist secret
  password_confirm: "Passwords do not match", // pragma: allowlist secret
};

describe("validateLogin", () => {
  it("applies the field rules (FR-1.7-03, AC-1.7-02)", () => {
    expect(validateLogin({ email: "", password: "" })).toEqual({
      email: "Enter your email",
      password: "Enter your password", // pragma: allowlist secret
    });
    expect(validateLogin({ email: "   ", password: "x" })).toEqual({
      email: "Enter your email",
    });
    const malformed = [
      "no-at",
      "a@b@c.test",
      "a b@c.test",
      "@x.test",
      "a@",
      `${"a".repeat(320)}@x.test`,
    ];
    expect(malformed[5]!.length).toBeGreaterThan(320);
    for (const email of malformed) {
      expect(validateLogin({ email, password: "x" })).toEqual({
        email: "Enter a valid email address",
      });
    }
    expect(
      validateLogin({ email: " Admin@Example.com ", password: "short" }), // pragma: allowlist secret
    ).toEqual({});
  });
});

describe("validateSignup", () => {
  const ok = {
    invite_code: "abcd-efgh",
    email: "a@b.test",
    password: "0123456789",
    password_confirm: "0123456789",
  };
  it("applies required, min 10 and confirmation rules (FR-1.7-03, AC-1.7-02)", () => {
    expect(
      validateSignup({
        invite_code: "",
        email: "",
        password: "",
        password_confirm: "",
      }),
    ).toEqual({
      invite_code: "Enter your invite code",
      email: "Enter your email",
      password: "Enter your password", // pragma: allowlist secret
      password_confirm: "Confirm your password", // pragma: allowlist secret
    });
    expect(validateSignup({ ...ok, invite_code: "   " })).toEqual({
      invite_code: "Enter your invite code",
    });
    expect(
      validateSignup({
        ...ok,
        password: "012345678",
        password_confirm: "012345678",
      }),
    ).toEqual({ password: "Password must be at least 10 characters" }); // pragma: allowlist secret
    expect(validateSignup(ok)).toEqual({});
    expect(validateSignup({ ...ok, password_confirm: "" })).toEqual({
      password_confirm: "Confirm your password", // pragma: allowlist secret
    });
    expect(validateSignup({ ...ok, password_confirm: "0123456788" })).toEqual({
      password_confirm: "Passwords do not match", // pragma: allowlist secret
    });
  });
});

describe("authErrorMessage", () => {
  it("maps App Flows codes and passes other messages through", () => {
    expect(
      authErrorMessage(new ApiError(401, "invalid_credentials", "x")),
    ).toBe("Email or password is incorrect");
    expect(authErrorMessage(new ApiError(400, "invite_invalid", "x"))).toBe(
      "This invite code is invalid or has expired",
    );
    expect(authErrorMessage(new ApiError(409, "email_taken", "x"))).toBe(
      "An account with this email already exists",
    );
    expect(
      authErrorMessage(
        new ApiError(
          429,
          "rate_limited",
          "Too many attempts, try again shortly.",
        ),
      ),
    ).toBe("Too many attempts, try again shortly.");
    expect(
      authErrorMessage(
        new ApiError(0, "network_error", "Can't reach the server."),
      ),
    ).toBe("Can't reach the server.");
    expect(authErrorMessage(new Error("boom"))).toBe(GENERIC_ERROR_MESSAGE);
    expect(authErrorMessage("str")).toBe(GENERIC_ERROR_MESSAGE);
  });
});

describe("serverFieldErrors", () => {
  const e422 = (field: string) =>
    new ApiError(
      422,
      "validation_error",
      "Some fields are missing or invalid.",
      null,
      {
        fields: [
          {
            field,
            message:
              "Value should have at least 10 items after validation, not 9",
          },
        ],
      },
    );
  it("maps 422 body.<field> paths to the page's own text", () => {
    expect(serverFieldErrors(e422("body.password"), SIGNUP_MAP)).toEqual({
      password: "Password must be at least 10 characters", // pragma: allowlist secret
    });
    expect(
      serverFieldErrors(e422("body.password_confirm"), SIGNUP_MAP),
    ).toEqual({
      password_confirm: "Passwords do not match", // pragma: allowlist secret
    });
    expect(serverFieldErrors(e422("body.role"), SIGNUP_MAP)).toEqual({});
    expect(
      serverFieldErrors(
        new ApiError(422, "validation_error", "m", null, { fields: "oops" }),
        SIGNUP_MAP,
      ),
    ).toEqual({});
    expect(
      serverFieldErrors(
        new ApiError(400, "invite_invalid", "m", null, {}),
        SIGNUP_MAP,
      ),
    ).toEqual({});
    expect(serverFieldErrors(new Error("x"), SIGNUP_MAP)).toEqual({});
  });
});
