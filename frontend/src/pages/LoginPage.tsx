import { useRef, useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate } from "react-router";
import { apiClient, type ApiClient } from "@/api/client";
import { login } from "@/api/auth";
import { useAuth } from "@/auth/useAuth";
import type { LoginLocationState } from "@/auth/AuthContext";
import {
  EMAIL_INVALID_MESSAGE,
  PASSWORD_REQUIRED_MESSAGE,
  authErrorMessage,
  serverFieldErrors,
  validateLogin,
  type FieldErrors,
  type LoginField,
} from "@/auth/validation";
import { AuthCard } from "@/components/auth/AuthCard";
import { FormError } from "@/components/auth/FormError";
import { FormField } from "@/components/auth/FormField";
import { SubmitButton } from "@/components/auth/SubmitButton";

const LOGIN_SERVER_FIELDS: Record<LoginField, string> = {
  email: EMAIL_INVALID_MESSAGE,
  password: PASSWORD_REQUIRED_MESSAGE,
};

export function LoginPage({ client = apiClient }: { client?: ApiClient }) {
  const { startSession } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const notice = (location.state as LoginLocationState | null)?.notice;

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [errors, setErrors] = useState<FieldErrors<LoginField>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const submittingRef = useRef(false);
  const emailRef = useRef<HTMLInputElement>(null);
  const passwordRef = useRef<HTMLInputElement>(null);

  function edit(field: LoginField, set: (v: string) => void) {
    return (value: string) => {
      set(value);
      setErrors((prev) => ({ ...prev, [field]: undefined }));
      setFormError(null);
    };
  }

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (submittingRef.current) return;
    const errs = validateLogin({ email, password });
    if (errs.email || errs.password) {
      setErrors(errs);
      setFormError(null);
      (errs.email ? emailRef : passwordRef).current?.focus();
      return;
    }
    setErrors({});
    setFormError(null);
    submittingRef.current = true;
    setSubmitting(true);
    let issuedToken: string | null = null;
    try {
      const { access_token } = await login(
        { email: email.trim(), password },
        client,
      );
      issuedToken = access_token;
      await startSession(access_token);
      navigate("/knowledge", { replace: true });
    } catch (err) {
      if (issuedToken) {
        // Best effort: revoke the refresh token and clear the cookie; ignored if it fails.
        // Awaited so the form stays busy and a quick retry's new cookie is not cleared.
        // Sent with the token this login issued: startSession has already cleared the store.
        await client
          .request("/auth/logout", {
            method: "POST",
            auth: false,
            headers: { Authorization: `Bearer ${issuedToken}` },
          })
          .catch(() => undefined);
      }
      const fe = serverFieldErrors(err, LOGIN_SERVER_FIELDS);
      if (Object.keys(fe).length > 0) setErrors(fe);
      else setFormError(authErrorMessage(err));
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  }

  return (
    <AuthCard>
      {notice && (
        <p
          role="status"
          className="mb-4 rounded-md bg-muted px-3 py-2 text-sm leading-5 font-medium text-foreground"
        >
          {notice}
        </p>
      )}
      <form
        noValidate
        onSubmit={onSubmit}
        aria-busy={submitting}
        className="flex flex-col gap-4"
      >
        <FormField
          id="email"
          label="Email"
          type="email"
          autoComplete="email"
          value={email}
          onChange={edit("email", setEmail)}
          error={errors.email}
          inputRef={emailRef}
        />
        <FormField
          id="password"
          label="Password"
          type="password"
          autoComplete="current-password"
          revealable
          value={password}
          onChange={edit("password", setPassword)}
          error={errors.password}
          inputRef={passwordRef}
        />
        <SubmitButton
          submitting={submitting}
          idleLabel="Log in"
          busyLabel="Logging in…"
        />
      </form>
      <FormError message={formError} />
      <p className="mt-6 text-center text-sm leading-5 font-medium text-muted-foreground">
        Don't have an account?{" "}
        <Link
          to="/signup"
          className="text-primary underline-offset-4 hover:underline focus-visible:underline"
        >
          Sign up
        </Link>
      </p>
    </AuthCard>
  );
}
