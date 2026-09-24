import { Alert } from "@/components/ui/alert";

/**
 * An /admin/* error. A 403 gets a hint because its cause is almost never the page:
 * either the switch is on User, or the backend is not running the dev verifier and
 * so never saw the admin preset as an admin.
 */
export function AdminError({ error }: { error: string | undefined }) {
  if (!error) return null;
  if (error.startsWith("AUTH_FORBIDDEN")) {
    return (
      <Alert>
        This identity is not an administrator. Switch to <b>Admin</b> in the header. If it still fails, the backend needs{" "}
        <code className="font-mono">AUTH__ENABLED=true</code>, <code className="font-mono">AUTH__PROVIDER=dev</code> and the admin
        preset&apos;s email in <code className="font-mono">AUTH__BOOTSTRAP_ADMIN_EMAILS</code>.
      </Alert>
    );
  }
  return <Alert>{error}</Alert>;
}
