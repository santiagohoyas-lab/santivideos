'use client';

import { useEffect, useState, useRef } from 'react';

interface VideoResult {
  title: string;
  url: string;
  snippet: string;
  platform: string;
  thumbnail?: string | null;
  duration?: string | null;
}

interface ContextMenuState {
  visible: boolean;
  x: number;
  y: number;
  video: VideoResult | null;
}

interface SearchResponse {
  query: string;
  platform: string;
  lang: string;
  page: number;
  per_platform: number;
  videos: VideoResult[];
  has_more: boolean;
}

type PlatformFilter = 'all' | 'youtube' | 'bilibili' | 'youku';

const PLATFORM_OPTIONS: { value: PlatformFilter; label: string }[] = [
  { value: 'all', label: 'Todas' },
  { value: 'youtube', label: 'YouTube' },
  { value: 'bilibili', label: 'Bilibili' },
  { value: 'youku', label: 'Youku' },
];

function platformColor(p: string): string {
  if (p === 'YouTube') return '#FF0000';
  if (p === 'Bilibili') return '#00A0E9';
  return '#0066FF';
}

/** Devuelve la URL del reproductor oficial incrustable de cada plataforma. */
function getEmbedUrl(video: VideoResult, origin = ''): string | null {
  const u = video.url || '';
  if (video.platform === 'YouTube') {
    const id =
      u.match(/[?&]v=([A-Za-z0-9_-]{11})/)?.[1] ||
      u.match(/youtu\.be\/([A-Za-z0-9_-]{11})/)?.[1];
    if (!id) return null;
    // YouTube exige el parámetro origin y el header Referer (Error 153 si faltan)
    const originParam = origin ? `&origin=${encodeURIComponent(origin)}` : '';
    return `https://www.youtube.com/embed/${id}?autoplay=1&rel=0${originParam}`;
  }
  if (video.platform === 'Bilibili') {
    const bvid = u.match(/BV[0-9A-Za-z]{10}/)?.[0];
    if (bvid) {
      return `https://player.bilibili.com/player.html?bvid=${bvid}&page=1&high_quality=1&autoplay=1`;
    }
    const aid = u.match(/\/av(\d+)/)?.[1];
    return aid
      ? `https://player.bilibili.com/player.html?aid=${aid}&page=1&high_quality=1&autoplay=1`
      : null;
  }
  if (video.platform === 'Youku') {
    const vid = u.match(/id_([A-Za-z0-9=+/]+)/)?.[1];
    return vid ? `https://player.youku.com/embed/${vid}` : null;
  }
  return null;
}

function PlatformBadge({ platform }: { platform: string }) {
  const color = platformColor(platform);
  return (
    <span
      className="rounded-md px-2 py-1 text-xs font-semibold shadow"
      style={{ backgroundColor: color, color: '#fff', textTransform: 'uppercase' }}
    >
      {platform}
    </span>
  );
}

export default function Home() {
  const [query, setQuery] = useState('');
  const [platform, setPlatform] = useState<PlatformFilter>('all');
  const [results, setResults] = useState<SearchResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadingYouku, setLoadingYouku] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [requestId, setRequestId] = useState(0);
  const [activeVideo, setActiveVideo] = useState<VideoResult | null>(null);
  const [origin, setOrigin] = useState('');
  const [isMobile, setIsMobile] = useState(false);
  const [contextMenu, setContextMenu] = useState<ContextMenuState>({ visible: false, x: 0, y: 0, video: null });
  const contextMenuRef = useRef<HTMLDivElement>(null);

  // Cerrar menú contextual al hacer clic fuera o scroll
  useEffect(() => {
    const handleClick = (e: MouseEvent) => {
      if (contextMenu.visible && contextMenuRef.current && !contextMenuRef.current.contains(e.target as Node)) {
        setContextMenu({ visible: false, x: 0, y: 0, video: null });
      }
    };
    const handleScroll = () => setContextMenu({ visible: false, x: 0, y: 0, video: null });
    document.addEventListener('click', handleClick);
    document.addEventListener('scroll', handleScroll, true);
    return () => {
      document.removeEventListener('click', handleClick);
      document.removeEventListener('scroll', handleScroll, true);
    };
  }, [contextMenu.visible]);

  const openContextMenu = (e: React.MouseEvent, video: VideoResult) => {
    e.preventDefault();
    e.stopPropagation();
    setContextMenu({ visible: true, x: e.clientX, y: e.clientY, video });
  };

  const copyVideoUrl = async () => {
    if (!contextMenu.video) return;
    try {
      await navigator.clipboard.writeText(contextMenu.video.url);
      // Opcional: feedback visual (toast) - por ahora solo cerramos
    } catch (err) {
      console.error('Error copiando al portapapeles:', err);
      // Fallback: crear un input temporal y usar execCommand (deprecated pero funciona en HTTP)
      try {
        const input = document.createElement('input');
        input.value = contextMenu.video.url;
        document.body.appendChild(input);
        input.select();
        document.execCommand('copy');
        document.body.removeChild(input);
      } catch (e) {
        console.error('Fallback también falló:', e);
      }
    } finally {
      setContextMenu({ visible: false, x: 0, y: 0, video: null });
    }
  };

  useEffect(() => {
    setOrigin(window.location.origin);
    setIsMobile(/Android|webOS|iPhone|iPad|iPod|BlackBerry|IEMobile|Opera Mini/i.test(navigator.userAgent));
  }, []);

  // Cerrar el reproductor con Escape y evitar scroll de fondo mientras está abierto
  useEffect(() => {
    if (!activeVideo) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setActiveVideo(null);
    };
    window.addEventListener('keydown', onKeyDown);
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      document.body.style.overflow = prevOverflow;
    };
  }, [activeVideo]);

  // Usa NEXT_PUBLIC_API_URL en producción, localhost en desarrollo
  const apiBase = process.env.NEXT_PUBLIC_API_URL || 'http://127.0.0.1:8000';

  const fetchResults = async (q: string, p: PlatformFilter) => {
    const trimmed = q.trim();
    if (!trimmed) return;
    const rid = Date.now() + Math.random();
    setRequestId(rid);
    setLoading(true);
    setLoadingYouku(false);
    setError(null);
    setResults(null);

    if (p === 'all') {
      try {
        // Carga rápida primero (sin Youku), luego Youku en segundo plano.
        const fastParams = new URLSearchParams({ query: trimmed, platform: 'all_fast', no_pagination: 'true', _: String(Date.now()) });
        const fastResp = await fetch(`${apiBase}/api/search?${fastParams.toString()}`);
        if (!fastResp.ok) throw new Error(`HTTP ${fastResp.status}`);
        const fastData: SearchResponse = await fastResp.json();
        setResults(fastData);
      } catch (err) {
        console.error('Error buscando:', err);
        setError('No se pudo completar la búsqueda. Revisa que el backend esté encendido.');
        setLoading(false);
        return;
      }

      setLoading(false);
      // Cargar Youku aparte y mezclar (sin bloquear la UI).
      setLoadingYouku(true);
      try {
        const youkuParams = new URLSearchParams({ query: trimmed, platform: 'youku', no_pagination: 'true', _: String(Date.now()) });
        const youkuResp = await fetch(`${apiBase}/api/search?${youkuParams.toString()}`);
        if (youkuResp.ok) {
          const youkuData: SearchResponse = await youkuResp.json();
          setResults((prev) => {
            if (!prev || prev.query !== trimmed) return prev;
            const seen = new Set(prev.videos.map((v) => v.url));
            const merged = [...prev.videos];
            for (const v of youkuData.videos) {
              if (!seen.has(v.url)) {
                seen.add(v.url);
                merged.push(v);
              }
            }
            return {
              ...prev,
              videos: merged,
              has_more: false, // Sin paginación
            };
          });
        }
      } catch (e) {
        console.warn('Youku tardó o falló:', e);
      } finally {
        setLoadingYouku(false);
      }
      return;
    }

    try {
      // Plataforma individual (incluye youku solo)
      const params = new URLSearchParams({ query: trimmed, platform: p, no_pagination: 'true', _: String(Date.now()) });
      const response = await fetch(`${apiBase}/api/search?${params.toString()}`);
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data: SearchResponse = await response.json();
      setResults(data);
    } catch (err) {
      console.error('Error buscando:', err);
      setError('No se pudo completar la búsqueda. Revisa que el backend esté encendido.');
    } finally {
      setLoading(false);
      setLoadingYouku(false);
    }
  };

  const handleSearch = async () => {
    const trimmed = query.trim();
    if (!trimmed) return;
    await fetchResults(trimmed, platform);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') handleSearch();
  };

  const embedUrl = activeVideo ? getEmbedUrl(activeVideo, origin) : null;
  // YouTube y Bilibili necesitan el Referer/origin del sitio; Youku va mejor sin referer
  const embedReferrerPolicy: React.HTMLAttributeReferrerPolicy =
    activeVideo?.platform === 'Youku' ? 'no-referrer' : 'strict-origin-when-cross-origin';

  return (
    <div className="min-h-screen bg-[#0f0f0f] text-[#f1f1f1]" style={{ fontFamily: 'Roboto, Arial, sans-serif' }}>
      {/* Barra superior estilo YouTube */}
      <header className="sticky top-0 z-10 bg-[#0f0f0f] border-b border-[#303030]">
        <div className="flex items-center justify-between px-4 md:px-6 h-14">
          <a href="#" className="flex items-center gap-2 text-white">
            <span className="text-2xl font-extrabold tracking-tight text-red-500">
              MagicSearch
            </span>
            <span className="text-xs text-[#aaa]">| Magia & Cartomagia</span>
          </a>
          <div className="hidden md:flex items-center gap-4">
            <span className="text-xs text-[#aaa]">YouTube · Bilibili · Youku</span>
          </div>
        </div>
      </header>

      {/* Barra de búsqueda */}
      <div className="max-w-3xl mx-auto px-4 pt-8 pb-6">
        <div className="flex flex-col gap-4">
          <div className="flex items-center gap-0">
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={handleKeyDown}
              placeholder="Busca magia: doble lift, empalme, cambio..."
              className="flex-1 bg-[#121212] border border-[#303030] rounded-l-full px-5 py-3 text-base md:text-lg focus:outline-none focus:border-amber-400/70 text-white placeholder-[#aaa]"
            />
            <button
              onClick={handleSearch}
              disabled={loading}
              className="bg-[#303030] hover:bg-[#3c3c3c] disabled:opacity-50 text-white px-6 py-3 rounded-r-full border-l border-[#303030] flex items-center gap-2 transition-colors"
              style={{ minWidth: '110px' }}
            >
              {loading ? 'Buscando...' : 'Buscar'}
            </button>
          </div>

          {/* Filtros de plataforma estilo YouTube (píldoras) */}
          <div className="flex flex-wrap gap-2">
            {PLATFORM_OPTIONS.map((opt) => (
              <button
                key={opt.value}
                onClick={() => {
                  setPlatform(opt.value);
                  if (query.trim()) {
                    fetchResults(query, opt.value);
                  }
                }}
                className="px-4 py-1.5 text-sm rounded-full transition-colors"
                style={{
                  backgroundColor: platform === opt.value ? '#f1f1f1' : '#272727',
                  color: platform === opt.value ? '#0f0f0f' : '#f1f1f1',
                  fontWeight: platform === opt.value ? 600 : 400,
                  border: '1px solid transparent',
                }}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* Contenido */}
      <main className="max-w-6xl mx-auto px-4 pb-16">
        {error && (
          <div className="mb-6 rounded-lg bg-[#1a1a1a] border border-[#666] px-4 py-3 text-sm text-red-300">
            {error}
          </div>
        )}

        {loading && !results && (
          <div className="text-center py-12 text-[#aaa]">
            {platform === 'all' ? 'Buscando en YouTube, Bilibili y Youku...' : 'Buscando...'}
          </div>
        )}

        {results && (
          <>
            {/* Resultados header */}
            <div className="flex flex-wrap items-center justify-between gap-2 mb-6">
              <div>
                <p className="text-sm text-[#aaa]">Resultados para</p>
                <h2 className="text-xl font-semibold text-white">“{results.query}”</h2>
                <p className="text-xs text-[#aaa] mt-1">
                  Plataforma: {results.platform === 'all' ? 'Todas' : results.platform}
                  {loadingYouku && ' · Cargando Youku...'}
                </p>
              </div>
              <p className="text-sm text-[#aaa]">{results.videos.length} videos encontrados</p>
            </div>

            {results.videos.length === 0 ? (
              <div className="py-12 text-center text-[#aaa] bg-[#121212] rounded-lg">
                No se encontraron videos para esta búsqueda.
              </div>
            ) : (
              <div className="grid gap-x-4 gap-y-8 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
                {results.videos.map((video, i) => (
                  <button
                    key={`${video.platform}-${video.url}-${i}`}
                    type="button"
                    onClick={() => setActiveVideo(video)}
                    onContextMenu={(e) => openContextMenu(e, video)}
                    aria-label={`Reproducir ${video.title}`}
                    className="group block w-full text-left"
                  >
                    {/* Miniatura estilo YouTube */}
                    <div className="relative overflow-hidden rounded-lg bg-[#0f0f0f] aspect-video">
                      {video.thumbnail ? (
                        // eslint-disable-next-line @next/next/no-img-element
                        <img
                          src={video.thumbnail}
                          alt={video.title}
                          className="h-full w-full object-cover transition-transform duration-300 group-hover:scale-105"
                          loading="lazy"
                          referrerPolicy="no-referrer"
                        />
                      ) : (
                        <div className="flex h-full w-full items-center justify-center bg-[#272727] text-[#888] text-sm">
                          Sin vista previa
                        </div>
                      )}
                      {/* Gradiente inferior para legibilidad */}
                      <div className="absolute inset-0 bg-gradient-to-t from-black/60 via-transparent to-transparent pointer-events-none" />
                      {/* Icono de play al pasar el ratón */}
                      <div className="absolute inset-0 flex items-center justify-center opacity-0 group-hover:opacity-100 transition-opacity pointer-events-none">
                        <span className="flex h-12 w-12 items-center justify-center rounded-full bg-black/75 text-white text-xl">
                          ▶
                        </span>
                      </div>
                      {/* Badge de duración abajo a la derecha */}
                      {video.duration && (
                        <div className="absolute bottom-2 right-2 rounded bg-black/80 px-1.5 py-0.5 text-xs font-semibold text-white tracking-wide">
                          {video.duration}
                        </div>
                      )}
                    </div>

                    {/* Título y meta */}
                    <div className="mt-3 flex gap-3">
                      {/* Avatar/icono de plataforma */}
                      <div
                        className="flex-shrink-0 w-8 h-8 rounded-full flex items-center justify-center text-xs font-bold"
                        style={{ backgroundColor: platformColor(video.platform), color: '#fff' }}
                      >
                        {video.platform[0]?.toUpperCase() || 'M'}
                      </div>
                      <div className="flex-1 min-w-0">
                        <h3 className="font-semibold text-white text-sm leading-5 line-clamp-2 group-hover:text-[#ffb900] transition-colors">
                          {video.title}
                        </h3>
                        <p className="text-xs text-[#aaa] mt-1">{video.platform}</p>
                        {video.snippet && (
                          <p className="text-xs text-[#aaa] mt-1 line-clamp-1">{video.snippet}</p>
                        )}
                      </div>
                    </div>
                  </button>
                ))}
              </div>
            )}
          </>
        )}

        {/* Estado vacío inicial */}
        {!loading && !results && !error && (
          <div className="py-16 text-center text-[#aaa]">
            <p className="text-4xl mb-4">🔮</p>
            <h3 className="text-lg font-semibold text-white mb-2">Busca tu truco de magia</h3>
            <p className="text-sm">
              Términos como &ldquo;forzaje&rdquo;, &ldquo;double lift&rdquo; o &ldquo;empalme&rdquo; devuelven
              tutoriales de YouTube, Bilibili y Youku.
            </p>
          </div>
        )}
      </main>

      {/* Footer */}
      <footer className="py-6 text-center text-xs text-[#777] border-t border-[#303030]">
        Buscador de magia &amp; cartomagia · YouTube · Bilibili · Youku
      </footer>

      {/* Reproductor interno (iframe oficial de cada plataforma) */}
      {activeVideo && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/85 p-3 md:p-6"
          onClick={() => setActiveVideo(null)}
        >
          <div
            className="w-full max-w-4xl overflow-hidden rounded-xl border border-[#303030] bg-[#181818] shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-3 px-4 py-3 border-b border-[#303030]">
              <div className="min-w-0 flex-1">
                <h3 className="text-sm md:text-base font-semibold text-white line-clamp-2">
                  {activeVideo.title}
                </h3>
                <div className="mt-1 flex items-center gap-2">
                  <PlatformBadge platform={activeVideo.platform} />
                  {activeVideo.duration && (
                    <span className="text-xs text-[#aaa]">{activeVideo.duration}</span>
                  )}
                </div>
              </div>
              <button
                type="button"
                onClick={() => setActiveVideo(null)}
                aria-label="Cerrar reproductor"
                className="flex-shrink-0 rounded-full bg-[#272727] hover:bg-[#3c3c3c] text-white w-8 h-8 flex items-center justify-center text-lg transition-colors"
              >
                ✕
              </button>
            </div>

            {(activeVideo.platform === 'Youku' || activeVideo.platform === 'Bilibili') && isMobile ? (
              // Youku/Bilibili en móvil: abrir directamente en nueva pestaña (embed no fiable en Brave/iOS)
              <div className="aspect-video w-full flex flex-col items-center justify-center gap-3 bg-[#121212] text-[#aaa] text-sm px-6 text-center">
                <p>Los vídeos de {activeVideo.platform} se abren en la plataforma original en móvil.</p>
                <a
                  href={activeVideo.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="rounded-full bg-[#f1f1f1] text-[#0f0f0f] px-4 py-2 font-semibold"
                >
                  Abrir en {activeVideo.platform}
                </a>
              </div>
            ) : embedUrl ? (
              <div className="aspect-video w-full bg-black">
                <iframe
                  key={embedUrl}
                  src={embedUrl}
                  title={activeVideo.title}
                  className="h-full w-full border-0"
                  allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; fullscreen"
                  allowFullScreen
                  referrerPolicy={embedReferrerPolicy}
                />
              </div>
            ) : (
              <div className="aspect-video w-full flex flex-col items-center justify-center gap-3 bg-[#121212] text-[#aaa] text-sm px-6 text-center">
                <p>Este vídeo no permite reproducción incrustada.</p>
                <a
                  href={activeVideo.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="rounded-full bg-[#f1f1f1] text-[#0f0f0f] px-4 py-2 font-semibold"
                >
                  Abrir en {activeVideo.platform}
                </a>
              </div>
            )}

            <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3 text-xs text-[#aaa]">
              <span>
                {(activeVideo.platform === 'Youku' || activeVideo.platform === 'Bilibili') && isMobile
                  ? `El vídeo se ha abierto en ${activeVideo.platform}.`
                  : embedUrl
                  ? 'Si el vídeo no carga o pide verificación, ábrelo en la plataforma.'
                  : 'Reproducción disponible solo en la plataforma original.'}
              </span>
              <a
                href={activeVideo.url}
                target="_blank"
                rel="noopener noreferrer"
                className="font-semibold text-white hover:text-[#ffb900] transition-colors"
              >
                Abrir en {activeVideo.platform} ↗
              </a>
            </div>
          </div>
        </div>
      )}

      {/* Menú contextual personalizado (clic derecho en tarjetas) */}
      {contextMenu.visible && contextMenu.video && (
        <div
          ref={contextMenuRef}
          className="fixed z-[100] bg-[#1f1f1f] border border-[#303030] rounded-lg shadow-xl py-1 min-w-[180px]"
          style={{ left: contextMenu.x, top: contextMenu.y }}
          onContextMenu={(e) => e.preventDefault()}
        >
          <button
            onClick={copyVideoUrl}
            className="w-full px-4 py-2 text-left text-sm text-white hover:bg-[#303030] flex items-center gap-2"
          >
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect>
              <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path>
            </svg>
            Copiar enlace del vídeo
          </button>
          <div className="border-t border-[#303030] my-1" />
          <a
            href={contextMenu.video.url}
            target="_blank"
            rel="noopener noreferrer"
            className="block px-4 py-2 text-left text-sm text-[#aaa] hover:bg-[#303030] hover:text-white flex items-center gap-2"
          >
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"></path>
              <polyline points="15 3 21 3 21 9"></polyline>
              <line x1="10" y1="14" x2="21" y2="3"></line>
            </svg>
            Abrir en {contextMenu.video.platform}
          </a>
        </div>
      )}
    </div>
  );
}