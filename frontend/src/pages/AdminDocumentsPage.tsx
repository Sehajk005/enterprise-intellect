import { useState } from "react";
import type { DocumentOut } from "@/api/types";
import { apiClient, type ApiClient } from "@/api/client";
import { AdminDocumentTable } from "@/components/admin/AdminDocumentTable";
import { UploadDocumentDialog } from "@/components/admin/UploadDocumentDialog";

export function AdminDocumentsPage({
  client = apiClient,
}: {
  client?: ApiClient;
}) {
  const [uploadOpen, setUploadOpen] = useState(false);
  // Not cleared on close (no title flicker while closing); the next Upload click clears it.
  const [replaceTarget, setReplaceTarget] = useState<DocumentOut | null>(null);
  return (
    <div className="p-4 md:p-6">
      <h1 className="text-xl leading-7 font-semibold text-fg">
        Company documents
      </h1>
      <AdminDocumentTable
        client={client}
        onUpload={() => {
          setReplaceTarget(null);
          setUploadOpen(true);
        }}
        onReplace={(doc) => {
          setReplaceTarget(doc);
          setUploadOpen(true);
        }}
      />
      <UploadDocumentDialog
        open={uploadOpen}
        onOpenChange={setUploadOpen}
        replaceTarget={replaceTarget}
        client={client}
      />
    </div>
  );
}
