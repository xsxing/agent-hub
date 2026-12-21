import { beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";

vi.mock("../api/assets", () => ({
  uploadAsset: vi.fn(),
}));

import { uploadAsset } from "../api/assets";
import {
  IMAGE_MAX_BYTES,
  IMAGE_MAX_COUNT,
  useImageAttachments,
} from "./useImageAttachments";

function pngFile(name = "a.png", size = 4, type = "image/png") {
  const file = new File([new Uint8Array(size)], name, { type });
  return file;
}

function pasteEvent(files, { preventDefault = vi.fn() } = {}) {
  return {
    clipboardData: {
      items: files.map((file) => ({
        kind: "file",
        type: file.type,
        getAsFile: () => file,
      })),
    },
    preventDefault,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  let counter = 0;
  uploadAsset.mockImplementation(async (file) => {
    counter += 1;
    return { id: `asset-${counter}`, mime: file.type, size: file.size };
  });
});

describe("useImageAttachments", () => {
  it("uploads selected images and builds request attachments", async () => {
    const state = useImageAttachments();
    const items = await state.addFiles([pngFile("a.png"), pngFile("b.png")]);

    expect(uploadAsset).toHaveBeenCalledTimes(2);
    expect(items).toHaveLength(2);
    expect(state.images.value.map((item) => item.asset_id)).toEqual([
      "asset-1",
      "asset-2",
    ]);
    expect(state.images.value[0].detail).toBe("auto");
    expect(state.buildImageRequest()).toEqual([
      { asset_id: "asset-1", detail: "auto" },
      { asset_id: "asset-2", detail: "auto" },
    ]);

    state.removeImage("asset-1");
    expect(state.images.value.map((item) => item.asset_id)).toEqual(["asset-2"]);
    state.clearImages();
    expect(state.images.value).toEqual([]);
    expect(state.buildImageRequest()).toEqual([]);
  });

  it("rejects unsupported types and oversized files before upload", async () => {
    const state = useImageAttachments();
    await state.addFiles([pngFile("a.txt", 4, "text/plain")]);
    expect(uploadAsset).not.toHaveBeenCalled();
    expect(state.error.value).toContain("PNG");

    const large = pngFile("big.png", 8);
    Object.defineProperty(large, "size", { value: IMAGE_MAX_BYTES + 1 });
    await state.addFiles([large]);
    expect(uploadAsset).not.toHaveBeenCalled();
    expect(state.error.value).toContain("2MB");
  });

  it("enforces the maximum image count", async () => {
    const state = useImageAttachments();
    const files = Array.from({ length: IMAGE_MAX_COUNT }, (_, i) =>
      pngFile(`a${i}.png`)
    );
    await state.addFiles(files);
    expect(state.images.value).toHaveLength(IMAGE_MAX_COUNT);
    uploadAsset.mockClear();

    await state.addFiles([pngFile("extra.png")]);
    expect(uploadAsset).not.toHaveBeenCalled();
    expect(state.error.value).toContain(`最多添加 ${IMAGE_MAX_COUNT} 张`);
  });

  it("handles pasted images synchronously and uploads them", async () => {
    const state = useImageAttachments();
    const preventDefault = vi.fn();
    const event = pasteEvent([pngFile("pasted.png")], { preventDefault });

    const handled = state.handlePaste(event);

    expect(handled).toBe(true);
    expect(preventDefault).toHaveBeenCalled();
    await vi.waitFor(() => expect(state.images.value).toHaveLength(1));
    expect(uploadAsset).toHaveBeenCalledTimes(1);
  });

  it("ignores non-image pastes and clears input value after selection", async () => {
    const state = useImageAttachments();
    const preventDefault = vi.fn();
    expect(
      state.handlePaste({
        clipboardData: {
          items: [
            { kind: "file", type: "text/plain", getAsFile: () => pngFile("a.txt", 2, "text/plain") },
          ],
        },
        preventDefault,
      })
    ).toBe(false);
    expect(preventDefault).not.toHaveBeenCalled();

    const target = { files: [pngFile("a.png")], value: "C:\\fakepath\\a.png" };
    await state.handleFileInput({ target });
    expect(target.value).toBe("");
    expect(state.images.value).toHaveLength(1);
  });

  it("resets pending images when session changes", async () => {
    const sessionId = ref("s-1");
    const state = useImageAttachments({ sessionId });
    await state.addFiles([pngFile("a.png")]);
    expect(state.images.value).toHaveLength(1);

    sessionId.value = "s-2";
    await vi.waitFor(() => expect(state.images.value).toEqual([]));
  });

  it("reports upload errors and keeps no item", async () => {
    uploadAsset.mockRejectedValueOnce(new Error("上传失败"));
    const state = useImageAttachments();
    await state.addFiles([pngFile("a.png")]);
    expect(state.images.value).toEqual([]);
    expect(state.error.value).toBe("上传失败");
  });
});
