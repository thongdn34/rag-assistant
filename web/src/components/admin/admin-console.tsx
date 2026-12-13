"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";

import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

import { AuditTab } from "./audit-tab";
import { ErpTab } from "./erp-tab";
import { ExperiencesTab } from "./experiences-tab";
import { OverviewTab } from "./overview-tab";
import { RunsTab } from "./runs-tab";
import { SkillsTab } from "./skills-tab";

const TABS = [
  { value: "overview", label: "Tổng quan" },
  { value: "runs", label: "Lượt chạy" },
  { value: "audit", label: "Nhật ký" },
  { value: "skills", label: "Kỹ năng" },
  { value: "experiences", label: "Kinh nghiệm" },
  { value: "erp", label: "Trình duyệt ERP" },
] as const;

type TabValue = (typeof TABS)[number]["value"];

const isTab = (value: string | null): value is TabValue => TABS.some((tab) => tab.value === value);

/** Admin console (SPEC §9.5); the active tab lives in `?tab=`. */
export function AdminConsole() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const raw = params.get("tab");
  const tab: TabValue = isTab(raw) ? raw : "overview";

  function select(value: unknown) {
    if (typeof value !== "string" || !isTab(value)) return;
    const next = new URLSearchParams(params.toString());
    if (value === "overview") next.delete("tab");
    else next.set("tab", value);
    const query = next.toString();
    router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
  }

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto flex w-full max-w-7xl flex-col gap-6 px-4 py-6">
        <h1 className="text-xl font-semibold">Quản trị</h1>
        <Tabs value={tab} onValueChange={select} className="gap-6">
          <TabsList variant="line" className="h-auto! w-full justify-start overflow-x-auto border-b pb-1">
            {TABS.map((item) => (
              <TabsTrigger key={item.value} value={item.value} className="flex-none px-3 py-1.5">
                {item.label}
              </TabsTrigger>
            ))}
          </TabsList>
          <TabsContent value="overview">
            <OverviewTab />
          </TabsContent>
          <TabsContent value="runs">
            <RunsTab />
          </TabsContent>
          <TabsContent value="audit">
            <AuditTab />
          </TabsContent>
          <TabsContent value="skills">
            <SkillsTab />
          </TabsContent>
          <TabsContent value="experiences">
            <ExperiencesTab />
          </TabsContent>
          <TabsContent value="erp">
            <ErpTab />
          </TabsContent>
        </Tabs>
      </div>
    </div>
  );
}
