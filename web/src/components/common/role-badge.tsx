import { Badge } from "@/components/ui/badge";
import type { Role } from "@/lib/api/types";
import { ROLE_LABELS } from "@/lib/labels";

export function RoleBadge({ role }: { role: Role }) {
  return <Badge variant="outline">{ROLE_LABELS[role]}</Badge>;
}
