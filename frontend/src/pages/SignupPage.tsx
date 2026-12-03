import { useRef, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router";
import { apiClient, type ApiClient } from "@/api/client";
import { signup } from "@/api/auth";
import type { LoginLocationState } from "@/auth/AuthContext";
import {
  ACCOUNT_CREATED_MESSAGE,
  EMAIL_INVALID_MESSAGE,
  INVITE_REQUIRED_MESSAGE,
  PASSWORDS_DIFFER_MESSAGE,
  PASSWORD_HINT,
  PASSWORD_TOO_SHORT_MESSAGE,
  authErrorMessage,
  serverFieldErrors,
  validateSignup,
  type FieldErrors,
  type SignupField,
} from "@/auth/validation";
import { AuthCard } from "@/components/auth/AuthCard";
import { FormError } from "@/components/auth/FormError";
import { FormField } from "@/components/auth/FormField";
import { SubmitButton } from "@/components/auth/SubmitButton";

const SIGNUP_SERVER_FIELDS: Record<SignupField, string> = {
  invite_code: INVITE_REQUIRED_MESSAGE,
  email: EMAIL_INVALID_MESSAGE,
  password: PASSWORD_TOO_SHORT_MESSAGE,
  password_confirm: PASSWORDS_DIFFER_MESSAGE,
};

const FIELD_ORDER: SignupField[] = [
  "invite_code",
  "email",
  "password",
  "password_confirm",
];

export function SignupPage({ client = apiClient }: { client?: ApiClient }) {
  const navigate = useNavigate();
  const [values, setValues] = useState<Record<SignupField, string>>({
    invite_code: "",
    email: "",
    password: "",
    password_confirm: "",
  });
  const [errors, setErrors] = useState<FieldErrors<SignupField>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const submittingRef = useRef(false);
  const inviteRef = useRef<HTMLInputElement>(null);
  const emailRef = useRef<HTMLInputElement>(null);
  const passwordRef = useRef<HTMLInputElement>(null);
  const confirmRef = useRef<HTMLInputElement>(null);

  function edit(field: SignupField) {
    return (value: string) => {
      setValues((prev) => ({ ...prev, [field]: value }));
      setErrors((prev) => ({ ...prev, [field]: undefined }));
      setFormError(null);
    };
  }

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (submittingRef.current) return;
    const errs = validateSignup(values);
    const firstInvalid = FIELD_ORDER.find((f) => errs[f]);
    if (firstInvalid) {
      setErrors(errs);
      setFormError(null);
      const targets = {
        invite_code: inviteRef,
        email: emailRef,
        password: passwordRef,
        password_confirm: confirmRef,
      };
      targets[firstInvalid].current?.focus();
      return;
    }
    setErrors({});
    setFormError(null);
    submittingRef.current = true;
    setSubmitting(true);
    try {
      await signup({ ...values, email: values.email.trim() }, client);
      navigate("/login", {
        state: { notice: ACCOUNT_CREATED_MESSAGE } satisfies LoginLocationState,
      });
    } catch (err) {
      const fe = serverFieldErrors(err, SIGNUP_SERVER_FIELDS);
      if (Object.keys(fe).length > 0) setErrors(fe);
      else setFormError(authErrorMessage(err));
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  }

  return (
    <AuthCard>
      <form
        noValidate
        onSubmit={onSubmit}
        aria-busy={submitting}
        className="flex flex-col gap-4"
      >
        <FormField
          id="invite_code"
          label="Invite code"
          autoComplete="off"
          autoCapitalize="characters"
          spellCheck={false}
          value={values.invite_code}
          onChange={edit("invite_code")}
          error={errors.invite_code}
          inputRef={inviteRef}
        />
        <FormField
          id="email"
          label="Email"
          type="email"
          autoComplete="email"
          value={values.email}
          onChange={edit("email")}
          error={errors.email}
          inputRef={emailRef}
        />
        <FormField
          id="password"
          label="Password"
          type="password"
          autoComplete="new-password"
          revealable
          hint={PASSWORD_HINT}
          value={values.password}
          onChange={edit("password")}
          error={errors.password}
          inputRef={passwordRef}
        />
        <FormField
          id="password_confirm"
          label="Confirm password"
          type="password"
          autoComplete="new-password"
          revealable
          value={values.password_confirm}
          onChange={edit("password_confirm")}
          error={errors.password_confirm}
          inputRef={confirmRef}
        />
        <SubmitButton
          submitting={submitting}
          idleLabel="Create account"
          busyLabel="Creating account…"
        />
      </form>
      <FormError message={formError} />
      <p className="mt-6 text-center text-sm leading-5 font-medium text-muted-foreground">
        Already have an account?{" "}
        <Link
          to="/login"
          className="text-primary underline-offset-4 hover:underline focus-visible:underline"
        >
          Log in
        </Link>
      </p>
    </AuthCard>
  );
}
