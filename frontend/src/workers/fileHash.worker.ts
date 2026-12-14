import { sha256 } from '@noble/hashes/sha2.js'
import { bytesToHex } from '@noble/hashes/utils.js'

self.onmessage = async ({ data: file }: MessageEvent<File>) => {
  try {
    const digest = sha256.create()
    const block = 1024 * 1024
    for (let start = 0; start < file.size; start += block) {
      digest.update(new Uint8Array(await file.slice(start, start + block).arrayBuffer()))
    }
    self.postMessage({ hash: bytesToHex(digest.digest()) })
  } catch {
    self.postMessage({ error: '无法读取文件，请重新选择' })
  }
}
