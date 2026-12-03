/** Wire types mirroring backend/app/schemas/auth.py and schemas/common.py. */
export interface TokenOut {
  access_token: string;
  expires_in: number;
}

export type Role = "user" | "admin";

export interface Me {
  id: string;
  email: string;
  role: Role;
  organization_id: string;
  organization_name: string;
  passkey_set: boolean;
  must_change_password: boolean;
}

export interface ErrorEnvelope {
  error: {
    code: string;
    message: string;
    request_id: string;
    details: Record<string, unknown>;
  };
}

export interface LoginIn {
  email: string;
  password: string;
}

export interface SignupIn {
  invite_code: string;
  email: string;
  password: string;
  password_confirm: string;
}

export interface SignupOut {
  id: string;
  email: string;
  role: Role;
}

export interface PasskeyIn {
  passkey: string;
}

export interface InviteIn {
  expires_in_days: number;
}

export interface InviteOut {
  code: string;
  expires_at: string;
}

export interface AdminTokenOut {
  admin_token: string;
  expires_in: number;
}
