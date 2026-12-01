// Enter 发送的统一判断：统一对话页（AgentChat）与 ResumeView 共用。
//
// 输入法合成保护：中文/日文等 IME 选词确认时，keydown 带 isComposing === true
// （部分浏览器还用 keyCode 229），此时 Enter 是"确认候选词"而不是"发送"——
// 直接发送会把过时/不完整的 v-model 草稿发出去并丢掉刚输入的文字。
// Shift+Enter 是换行，也不发送。
export function shouldSendOnEnter(event) {
  if (event.isComposing || event.keyCode === 229) return false;
  return event.key === "Enter" && !event.shiftKey;
}
