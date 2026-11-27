import * as Dialog from "@radix-ui/react-dialog";
import { FileUp, Loader2, X } from "lucide-react";
import { useRef, useState, type ChangeEvent } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { apiPost } from "@/shared/api/client";
import { errorMessage } from "@/features/checkin/checkin-format";

type BackupRecord = {
  index: number;
  outcome: "importable" | "skipped" | "invalid";
  site_system?: string;
  site_name?: string;
  account_name?: string;
  auth_type?: string;
  reason?: string;
};

type PreviewResponse = {
  summary: {
    version: string;
    timestamp: number;
    importable: number;
    skipped: number;
    invalid: number;
    records: BackupRecord[];
  };
  duplicates: number;
  name_conflicts: number;
  sites: { reused: number; new: number };
};

type ApplyResponse = {
  result: {
    added_sites: number;
    added_accounts: number;
    replaced_accounts: number;
    skipped_duplicates: number;
    skipped_name_conflicts: number;
  };
};

export function AllAPIHubImportDialog({
  open,
  onClose,
  onImported,
}: {
  open: boolean;
  onClose: () => void;
  onImported: () => void;
}) {
  const backupText = useRef<string | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const [fileName, setFileName] = useState("");
  const [preview, setPreview] = useState<PreviewResponse | null>(null);
  const [duplicatePolicy, setDuplicatePolicy] = useState("add_only");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  function reset() {
    backupText.current = null;
    if (fileInput.current) fileInput.current.value = "";
    setFileName("");
    setPreview(null);
    setDuplicatePolicy("add_only");
    setError("");
    setNotice("");
  }

  function close() {
    reset();
    onClose();
  }

  async function onFileChange(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (!file) return;
    setError("");
    setNotice("");
    setPreview(null);
    if (file.size > 16 * 1024 * 1024) {
      backupText.current = null;
      setFileName("");
      setError("备份文件超过 16 MiB 限制");
      return;
    }
    try {
      const text = await file.text();
      const parsed: unknown = JSON.parse(text);
      if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
        throw new Error("format");
      }
      backupText.current = text;
      setFileName(file.name);
    } catch {
      backupText.current = null;
      setFileName("");
      setError("无法读取 JSON 备份，请检查文件格式");
    }
  }

  async function runPreview() {
    const text = backupText.current;
    if (!text || loading) return;
    setLoading(true);
    setError("");
    setNotice("");
    try {
      const backup: unknown = JSON.parse(text);
      const response = await apiPost<PreviewResponse>("/import/all-api-hub/preview", { backup });
      setPreview(response);
    } catch (cause) {
      setPreview(null);
      setError(errorMessage(cause, "备份预览失败"));
    } finally {
      setLoading(false);
    }
  }

  async function applyImport() {
    const text = backupText.current;
    if (!text || !preview || preview.summary.importable === 0 || loading) return;
    setLoading(true);
    setError("");
    setNotice("");
    try {
      const backup: unknown = JSON.parse(text);
      const response = await apiPost<ApplyResponse>("/import/all-api-hub/apply", {
        backup,
        duplicate_policy: duplicatePolicy,
      });
      const result = response.result;
      setNotice(`已导入 ${result.added_accounts} 个账号、${result.added_sites} 个站点。替换 ${result.replaced_accounts} 个重复账号，跳过重复 ${result.skipped_duplicates} 个、名称冲突 ${result.skipped_name_conflicts} 个。`);
      onImported();
    } catch (cause) {
      setError(errorMessage(cause, "导入失败"));
    } finally {
      setLoading(false);
    }
  }

  const reviewRecords = preview?.summary.records.filter((record) => record.outcome !== "importable") ?? [];

  return (
    <Dialog.Root open={open} onOpenChange={(nextOpen) => { if (!nextOpen) close(); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-foreground/30" />
        <Dialog.Content className="fixed inset-3 z-50 flex min-h-0 flex-col gap-4 overflow-hidden rounded-xl border bg-background p-4 shadow-lg sm:inset-y-[7vh] sm:inset-x-[12vw] sm:p-6 lg:inset-x-[20vw]">
          <div className="pr-8">
            <Dialog.Title className="text-lg font-semibold">导入 All API Hub 备份</Dialog.Title>
            <Dialog.Description className="mt-1 text-xs leading-5 text-muted-foreground">
              先预览兼容账号与站点，再选择重复账号策略。New API PAT、Cookie 与 Sub2API 刷新会话按各自认证类型导入。
            </Dialog.Description>
          </div>

          <div className="space-y-2">
            <Label htmlFor="all-api-hub-backup" className="text-xs">JSON 备份文件</Label>
            <Input ref={fileInput} id="all-api-hub-backup" type="file" accept=".json,application/json" onChange={(event) => void onFileChange(event)} />
            {fileName ? <p className="text-xs text-muted-foreground">已选择 {fileName}</p> : null}
          </div>

          <div className="flex flex-wrap items-end gap-2">
            <Button variant="secondary" disabled={!fileName || loading} onClick={() => void runPreview()}>
              {loading ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : <FileUp className="size-4" aria-hidden="true" />}
              预览
            </Button>
            <div className="min-w-64 flex-1 space-y-1">
              <Label htmlFor="all-api-hub-duplicate-policy" className="text-xs">重复账号处理</Label>
              <Select value={duplicatePolicy} onValueChange={setDuplicatePolicy}>
                <SelectTrigger id="all-api-hub-duplicate-policy" className="w-full"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="add_only">保留现有凭据，仅添加新账号</SelectItem>
                  <SelectItem value="replace_matching">显式替换身份匹配账号凭据</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>

          {preview ? (
            <div className="min-h-0 flex-1 space-y-3 overflow-y-auto rounded-md border p-3">
              <div className="flex flex-wrap gap-2 text-xs">
                <Badge variant="outline">备份 V{preview.summary.version}</Badge>
                <Badge variant="secondary">可导入 {preview.summary.importable}</Badge>
                <Badge variant="outline">跳过 {preview.summary.skipped}</Badge>
                <Badge variant="destructive">无效 {preview.summary.invalid}</Badge>
                <Badge variant="outline">重复 {preview.duplicates}</Badge>
                <Badge variant="outline">名称冲突 {preview.name_conflicts}</Badge>
                <Badge variant="outline">复用站点 {preview.sites.reused} · 新建 {preview.sites.new}</Badge>
              </div>
              {reviewRecords.length ? (
                <div className="space-y-2 border-t pt-3">
                  <p className="text-xs font-medium">未导入记录</p>
                  {reviewRecords.map((record) => (
                    <div key={record.index} className="rounded border border-border/70 px-3 py-2 text-xs">
                      <p className="font-medium">记录 {record.index}{record.site_name ? ` · ${record.site_name}` : ""}{record.account_name ? ` · ${record.account_name}` : ""}</p>
                      <p className="mt-1 text-muted-foreground">{record.reason ?? "认证或站点类型不支持"}</p>
                    </div>
                  ))}
                </div>
              ) : <p className="border-t pt-3 text-xs text-muted-foreground">所有记录均可映射到受支持的认证类型。</p>}
            </div>
          ) : (
            <div className="flex min-h-32 flex-1 items-center justify-center rounded-md border border-dashed px-4 text-center text-xs text-muted-foreground">
              选择备份文件后查看版本、账号、站点和重复项摘要。
            </div>
          )}

          {error ? <p role="alert" className="text-xs text-destructive">{error}</p> : null}
          {notice ? <p role="status" className="text-xs text-muted-foreground">{notice}</p> : null}
          <p className="text-[11px] leading-5 text-muted-foreground">预览和账号摘要不显示凭据。未知站点、未知认证类型、缺少必需会话字段或不兼容会话会列出原因并跳过。</p>

          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={close} disabled={loading}>关闭</Button>
            <Button disabled={!preview || preview.summary.importable === 0 || loading} onClick={() => void applyImport()}>
              {loading ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : null}
              应用导入
            </Button>
          </div>
          <Dialog.Close className="absolute right-4 top-4 rounded-sm p-1" aria-label="关闭导入面板">
            <X className="size-4" aria-hidden="true" />
          </Dialog.Close>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
