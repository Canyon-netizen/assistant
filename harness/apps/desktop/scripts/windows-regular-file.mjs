/** Read packaging bytes from the verified handle, including on Windows. */
import { constants } from 'node:fs'
import { lstat, open } from 'node:fs/promises'

/**
 * @param {string} path File selected by the packaging step.
 * @param {string} message Diagnostic for link-shaped or non-regular entries.
 * @returns {Promise<Buffer>} Bytes read from the verified file.
 */
export async function readWindowsRegularFile(path, message) {
  const handle = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK).catch(error => {
    if (error.code !== 'ELOOP') throw error
    throw new Error(message, { cause: error })
  })
  try {
    // Windows may not offer a no-follow open. Compare the opened identity with the directory entry.
    const info = await handle.stat({ bigint: true })
    const entry = await lstat(path, { bigint: true })
    if (!info.isFile() || !entry.isFile() || info.dev !== entry.dev || info.ino !== entry.ino) throw new Error(message)
    return await handle.readFile()
  } finally {
    await handle.close()
  }
}
