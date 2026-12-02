/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_API_URL?: string
  readonly VITE_KEYCLOAK_URL?: string
  readonly VITE_KEYCLOAK_REALM?: string
  readonly VITE_MP_PUBLIC_KEY?: string
  readonly VITE_MP_PAYER_EMAIL?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
