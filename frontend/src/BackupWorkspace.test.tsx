import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import BackupWorkspace from "./BackupWorkspace";
import { api } from "./api";
import type { BackupCatalog, LocalBackup } from "./api";

afterEach(() => vi.restoreAllMocks());
const saved: LocalBackup = {
  id: "backup",
  kind: "created",
  status: "READY",
  created_at: "2026-12-25T12:00:00Z",
  snapshot_at: "2026-12-25T12:00:00Z",
  row_counts: { assignments: 1, submissions: 2 },
  file_count: 2,
  size_bytes: 2048,
};
const perform = async (task: () => Promise<void>) => {
  await task();
};

it("creates, verifies and restores a separate copy only after confirmation", async () => {
  const catalog: BackupCatalog = {
    backups: [],
    copies: [],
    max_archive_bytes: 10000,
  };
  const json = vi
    .spyOn(api, "json")
    .mockImplementation(async (path, method, body) => {
      if (path === "/local-backups" && method === "POST") {
        catalog.backups = [saved];
        return saved;
      }
      if (path === "/local-backups") return structuredClone(catalog);
      if (path === "/local-backups/backup/verify") return { verified: true };
      if (path === "/local-backups/backup/restore-copy") {
        expect(body).toMatchObject({ confirm_copy: true });
        expect(
          (body as { idempotency_key: string }).idempotency_key,
        ).toBeTruthy();
        catalog.copies = [
          {
            ...saved,
            id: "recovery",
            kind: "recovery_copy",
            preview_command: "make recovery-serve COPY=recovery",
          },
        ];
        return catalog.copies[0];
      }
      throw new Error(`Unexpected ${path}`);
    });
  const user = userEvent.setup();
  render(<BackupWorkspace busy={false} perform={perform} />);
  await screen.findByText("No backups saved yet. Create one above.");
  await user.click(screen.getByRole("button", { name: "Create backup" }));
  const download = await screen.findByRole("link", { name: "Download backup" });
  expect(download).toHaveAttribute(
    "href",
    "/api/v1/local-backups/backup/download",
  );
  await user.click(screen.getByRole("button", { name: "Verify backup" }));
  await screen.findByText(/Backup verified:/);
  await user.click(screen.getByRole("button", { name: "Restore copy" }));
  const restore = screen.getByRole("button", { name: "Create recovery copy" });
  expect(restore).toBeDisabled();
  expect(json.mock.calls.some(([path]) => path.includes("restore-copy"))).toBe(
    false,
  );
  await user.click(
    screen.getByRole("checkbox", { name: /I want to create a separate/ }),
  );
  await user.click(restore);
  await screen.findByText("make recovery-serve COPY=recovery");
  expect(
    screen.getByText(/Your original workspace is still active/),
  ).toBeInTheDocument();
  expect(
    json.mock.calls.every(([path]) => path.startsWith("/local-backups")),
  ).toBe(true);
});

it("imports downloaded ZIPs and blocks oversized archives before sending", async () => {
  const catalog: BackupCatalog = {
    backups: [],
    copies: [],
    max_archive_bytes: 1024,
  };
  vi.spyOn(api, "json").mockImplementation(async () =>
    structuredClone(catalog),
  );
  const upload = vi.spyOn(api, "uploadBackup").mockImplementation(async () => {
    catalog.backups = [{ ...saved, kind: "imported" }];
    return catalog.backups[0];
  });
  const user = userEvent.setup();
  render(<BackupWorkspace busy={false} perform={perform} />);
  await screen.findByText("No backups saved yet. Create one above.");
  await user.upload(
    screen.getByLabelText("Backup archive"),
    new File(["x".repeat(1025)], "large.zip", { type: "application/zip" }),
  );
  expect(screen.getByRole("button", { name: "Import backup" })).toBeDisabled();
  expect(upload).not.toHaveBeenCalled();
  await user.upload(
    screen.getByLabelText("Backup archive"),
    new File(["synthetic"], "saved.agbackup.zip", { type: "application/zip" }),
  );
  await user.click(screen.getByRole("button", { name: "Import backup" }));
  await waitFor(() => expect(upload).toHaveBeenCalledOnce());
  await screen.findByRole("link", { name: "Download backup" });
});
