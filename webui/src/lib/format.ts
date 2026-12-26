/** 通用格式化与小工具 */

const CHANNEL_PALETTE = [
  '#2F6F5E', '#B46A3C', '#4B6B82', '#7A6B52', '#5A7B68', '#9A5B5B', '#646E85', '#A37A2F',
]

/** 根据频道标识稳定取一个颜色 */
export function channelColor(key: string | number | null | undefined): string {
  const text = String(key ?? '')
  let hash = 0
  for (let i = 0; i < text.length; i += 1) {
    hash = (hash * 31 + text.charCodeAt(i)) >>> 0
  }
  return CHANNEL_PALETTE[hash % CHANNEL_PALETTE.length]
}

/** 取文件扩展名（大写短标签） */
export function fileTag(filename: string): string {
  const m = /\.([a-z0-9]+)$/i.exec(filename || '')
  return m ? m[1].toUpperCase() : 'FILE'
}

/** 判断音频 / 视频，用于文件类型徽标配色 */
export function fileKind(filename: string): 'audio' | 'video' {
  const ext = (filename.split('.').pop() || '').toLowerCase()
  return ['mp3', 'm4a', 'flac', 'aac', 'mp4a', 'wav', 'ogg', 'opus'].includes(ext) ? 'audio' : 'video'
}

/** 文件名去掉路径后显示 */
export function baseName(path: string): string {
  if (!path) return ''
  const parts = path.split(/[\\/]/)
  return parts[parts.length - 1] || path
}

/** 秒/字节等简单数值安全转换 */
export function toNumber(value: string | number | null | undefined): number {
  const n = Number(value)
  return Number.isFinite(n) ? n : 0
}
