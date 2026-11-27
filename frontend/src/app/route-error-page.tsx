import { useRouteError } from "react-router-dom";

import { isChunkLoadError } from "@/app/chunk-recovery";
import { Button } from "@/components/ui/button";

export function RouteErrorPage() {
  const error = useRouteError();
  const chunkFailed = isChunkLoadError(error);

  return (
    <main className="flex min-h-screen items-center justify-center bg-background px-6 text-foreground">
      <div role="alert" className="max-w-sm text-center">
        <h1 className="text-lg font-medium">{chunkFailed ? "页面资源未能加载" : "页面暂时无法显示"}</h1>
        <p className="mt-2 text-sm text-muted-foreground">
          {chunkFailed ? "可能刚刚更新了版本，或连接暂时中断。请刷新页面重试。" : "请刷新页面重试；如果仍然出现此提示，请反馈出错前的操作。"}
        </p>
        <Button className="mt-5" onClick={() => window.location.reload()}>刷新页面</Button>
      </div>
    </main>
  );
}
