import { PublicDemoNotice } from "@/components/app-shell/public-demo-notice";
import { RequireAuth } from "@/components/app-shell/require-auth";
import { TopBar } from "@/components/app-shell/top-bar";

export default function PortalLayout({ children }: { children: React.ReactNode }) {
  return (
    <RequireAuth>
      <div className="flex h-dvh flex-col">
        <TopBar />
        <PublicDemoNotice />
        <main id="main" className="flex min-h-0 flex-1 flex-col">
          {children}
        </main>
      </div>
    </RequireAuth>
  );
}
