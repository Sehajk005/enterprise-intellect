import { apiClient, type ApiClient } from "@/api/client";
import { InviteForm } from "@/components/admin/InviteForm";

export function AdminInvitesPage({
  client = apiClient,
}: {
  client?: ApiClient;
}) {
  return (
    <div className="p-4 md:p-6">
      <h1 className="text-xl leading-7 font-semibold text-fg">Invite users</h1>
      <InviteForm client={client} />
    </div>
  );
}
