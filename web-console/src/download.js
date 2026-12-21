// 浏览器下载辅助：把 Blob 包装成临时 <a download> 并触发点击。
export function triggerDownload(
  blob,
  filename,
  { document: doc = typeof document !== "undefined" ? document : null, urlApi = typeof URL !== "undefined" ? URL : null } = {}
) {
  if (!doc || !urlApi || !blob) return false;
  const url = urlApi.createObjectURL(blob);
  const link = doc.createElement("a");
  link.href = url;
  link.download = filename || "download";
  doc.body.appendChild(link);
  link.click();
  link.remove();
  const revoke = () => {
    try {
      urlApi.revokeObjectURL(url);
    } catch {
      // 忽略释放失败
    }
  };
  if (typeof setTimeout === "function") setTimeout(revoke, 1000);
  else revoke();
  return true;
}
