import { useEffect, useState } from 'react';

const TMDB_IMAGE_PREFIX = 'https://image.tmdb.org/t/p/';
const MANGADEX_COVER_PREFIX = 'https://uploads.mangadex.org/covers/';

export function resolveMediaImageUrl(src: string | null | undefined): string | null {
  if (!src) return null;
  if (src.startsWith(TMDB_IMAGE_PREFIX)) {
    return `/api/v1/media/tmdb-image/${src.slice(TMDB_IMAGE_PREFIX.length)}`;
  }
  if (src.startsWith(MANGADEX_COVER_PREFIX)) {
    return `/api/v1/media/mangadex-cover/${src.slice(MANGADEX_COVER_PREFIX.length)}`;
  }
  return src;
}

interface Props {
  src: string | null;
  alt: string;
  className?: string;
  landscape?: boolean;
}

function looksLandscapeUrl(url: string | null): boolean {
  if (!url) return false;
  return url.includes('/header') || url.includes('capsule_') || url.includes('/steam/apps/');
}

// Показывает placeholder, если image_url отсутствует или не загрузился.
export function MediaImage({ src, alt, className, landscape: landscapeProp }: Props) {
  const resolvedSrc = resolveMediaImageUrl(src);
  const [failed, setFailed] = useState(false);
  const [landscape, setLandscape] = useState(() => Boolean(landscapeProp) || looksLandscapeUrl(resolvedSrc));

  useEffect(() => {
    setFailed(false);
    setLandscape(Boolean(landscapeProp) || looksLandscapeUrl(resolvedSrc));
  }, [resolvedSrc, landscapeProp]);

  const isLandscape = Boolean(landscapeProp || landscape);
  const showImage = resolvedSrc !== null && resolvedSrc !== '' && !failed;
  return (
    <div className={`media-image ${isLandscape ? 'media-image--landscape' : ''} ${className ?? ''}`}>
      {showImage ? (
        <img
          src={resolvedSrc as string}
          alt={alt}
          loading="lazy"
          onLoad={(e) => {
            const el = e.currentTarget;
            if (el.naturalWidth && el.naturalHeight) {
              setLandscape(el.naturalWidth > el.naturalHeight * 1.15);
            }
          }}
          onError={() => setFailed(true)}
        />
      ) : (
        <div className="media-image__placeholder" aria-label={alt}>
          <span>Нет изображения</span>
        </div>
      )}
    </div>
  );
}
