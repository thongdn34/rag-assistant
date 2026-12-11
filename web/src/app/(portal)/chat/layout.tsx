import { ChatWorkspace } from "@/components/chat/chat-workspace";

/** The workspace lives in the layout so a new conversation's run keeps streaming across `/chat` → `/chat/[id]`. */
export default function ChatLayout({ children }: { children: React.ReactNode }) {
  return (
    <>
      <ChatWorkspace />
      {children}
    </>
  );
}
