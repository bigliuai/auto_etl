// Shared types generated from / mirrored against backend/app/models (enum catalogue §3.14).

export interface User {
  id: number;
  email: string;
  display_name: string;
  company_domain: string;
  created_at: string;
  last_login_at: string | null;
}

export interface ApiError {
  status: number;
  detail: string;
}
