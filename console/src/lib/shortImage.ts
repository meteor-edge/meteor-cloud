/** ``repo/app:1.2@sha256:…`` → ``repo/app:1.2``: show the whole one on hover. */
export function shortImage(image: string): string {
  const at = image.indexOf("@sha256:");
  return at > 0 ? image.slice(0, at) : image;
}
