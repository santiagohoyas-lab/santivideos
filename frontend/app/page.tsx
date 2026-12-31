'use client';

import { useState } from 'react';

interface VideoResult {
  title: string;
  url: string;
  snippet: string;
  platform: string;
  thumbnail?: string | null;
  duration?: string | null;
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

interface YoukuData {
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

export default function Home() {
  const [query, setQuery] = useState('');
  const [platform, setPlatform] = useState<PlatformFilter>('all');
  const [results, setResults] = useState<SearchResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadingYouku, setLoadingYouku] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [requestId, setRequestId] = useState(0);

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

    // Cache-busting parameter to prevent browser caching
    const cacheBust = `_=${Date.now()}`;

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

  return (
    <div className="min-h-screen bg-gradient-to-br from-slate-950 via-purple-950 to-slate-900 text-slate-100 p-6 md:p-10">
      <main className="max-w-6xl mx-auto">
        <div className="text-center mb-10">
          <h1 className="text-4xl md:text-5xl font-extrabold tracking-tight mb-4 bg-gradient-to-r from-amber-300 to-purple-300 bg-clip-text text-transparent">
            Buscador de Magia & Cartomagia
          </h1>
          <p className="text-slate-400 text-lg max-w-2xl mx-auto">
            Busca técnicas en YouTube, Bilibili y Youku.
          </p>
        </div>

        <div className="mb-8 space-y-4 rounded-2xl border border-slate-700/50 bg-slate-800/40 p-4 shadow-2xl backdrop-blur">
          <div className="flex gap-3">
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={handleKeyDown}
              placeholder="Ej: doble lift, empalme, ambiciosa..."
              className="flex-1 bg-slate-900/40 border border-slate-700/50 rounded-xl px-4 py-3 text-lg focus:outline-none focus:border-amber-400/60 text-slate-100 placeholder-slate-500"
            />
            <button
              onClick={handleSearch}
              disabled={loading}
              className="bg-gradient-to-r from-amber-500 to-amber-600 hover:from-amber-400 hover:to-amber-500 text-slate-950 font-bold px-8 py-3 rounded-xl transition-all shadow-lg disabled:opacity-50"
            >
              {loading ? 'Buscando...' : 'Buscar'}
            </button>
          </div>

          <div className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm text-slate-400 mr-1">Plataforma:</span>
              {PLATFORM_OPTIONS.map((opt) => (
                <button
                  key={opt.value}
                  onClick={() => {
                    setPlatform(opt.value);
                  }}
                  className={`rounded-full px-3 py-1.5 text-sm border transition-colors ${
                    platform === opt.value
                      ? 'bg-amber-500 text-slate-950 border-amber-400 font-semibold'
                      : 'bg-slate-900/40 text-slate-300 border-slate-700 hover:border-slate-500'
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>

          </div>
        </div>

        {error && (
          <div className="mb-8 rounded-xl border border-red-500/30 bg-red-950/30 px-4 py-3 text-red-200">
            {error}
          </div>
        )}

        {loading && !results && (
          <div className="text-slate-300 bg-slate-900/40 border border-slate-700/40 rounded-xl p-4">
            Buscando resultados...
            {platform === 'all' && <span className="text-slate-400"> (Youku puede tardar un poco más y se cargará aparte)</span>}
          </div>
        )}

        {results && (
          <div className="space-y-6">
            <div className="flex flex-wrap items-end justify-between gap-4 border-b border-slate-700/50 pb-4">
              <div>
                <p className="text-sm text-slate-400">Resultados para</p>
                <h2 className="text-2xl font-semibold text-slate-100">“{results.query}”</h2>
                <p className="mt-1 text-xs text-slate-500">
                  Plataforma: {labelForPlatform(results.platform)}
                </p>
                {loadingYouku && (
                  <p className="mt-2 text-xs text-amber-300/90">Cargando resultados de Youku...</p>
                )}
              </div>
              <p className="text-sm text-slate-400">{results.videos.length} videos encontrados</p>
            </div>

            {results.videos.length === 0 ? (
              <div className="rounded-xl border border-slate-700/50 bg-slate-800/40 p-6 text-slate-400">
                No se encontraron videos para esta búsqueda.
              </div>
            ) : (
              <div className="grid gap-6 sm:grid-cols-2 xl:grid-cols-3">
                {results.videos.map((video, i) => (
                  <a
                    key={`${video.platform}-${video.url}-${i}`}
                    href={video.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="group overflow-hidden rounded-2xl border border-slate-700/60 bg-slate-800/60 hover:border-amber-400/60 hover:bg-slate-800 transition-all shadow-lg"
                  >
                    <div className="relative aspect-video bg-slate-900 overflow-hidden">
                      {video.thumbnail ? (
                        // eslint-disable-next-line @next/next/no-img-element
                        <img
                          src={video.thumbnail}
                          alt={video.title}
                          className="h-full w-full object-cover transition-transform duration-300 group-hover:scale-[1.02]"
                          loading="lazy"
                          referrerPolicy="no-referrer"
                        />
                      ) : (
                        <div className="flex h-full w-full items-center justify-center text-slate-500">
                          Sin vista previa
                        </div>
                      )}
                      <div className="absolute inset-0 bg-gradient-to-t from-black/55 via-transparent to-transparent pointer-events-none" />
                      <div className="absolute top-3 left-3">
                        <PlatformBadge platform={video.platform} />
                      </div>
                      {video.duration && (
                        <div className="absolute bottom-2 right-2 rounded bg-black/80 px-1.5 py-0.5 text-xs font-semibold text-white tracking-wide">
                          {video.duration}
                        </div>
                      )}
                    </div>
                    <div className="p-4">
                      <h3 className="font-semibold text-slate-100 leading-snug group-hover:text-amber-300 transition-colors line-clamp-2">
                        {video.title}
                      </h3>
                      <p className="mt-2 text-sm text-slate-400 line-clamp-2">{video.snippet || 'Ver video'}</p>
                      <p className="mt-3 text-xs text-slate-500 break-all line-clamp-1">{video.url}</p>
                    </div>
                  </a>
                ))}
              </div>
            )}
          </div>
        )}
      </main>
    </div>
  );
}

function getPageNumbers(current: number, hasMore: boolean) {
  const start = Math.max(1, current - 2);
  const end = current + (hasMore ? 2 : 0);
  const pages: number[] = [];
  for (let i = start; i <= end; i++) pages.push(i);
  if (!pages.includes(1)) pages.unshift(1);
  return Array.from(new Set(pages)).sort((a, b) => a - b);
}

function labelForPlatform(platform: string) {
  switch (platform) {
    case 'youtube':
      return 'YouTube';
    case 'bilibili':
      return 'Bilibili';
    case 'youku':
      return 'Youku';
    default:
      return 'Todas';
  }
}

function PlatformBadge({ platform }: { platform: string }) {
  const styles: Record<string, string> = {
    YouTube: 'bg-red-600/90 text-white',
    Bilibili: 'bg-sky-500/90 text-white',
    Youku: 'bg-blue-600/90 text-white',
  };
  const cls = styles[platform] || 'bg-slate-700/90 text-white';
  return (
    <span className={`rounded-md px-2 py-1 text-xs font-semibold shadow ${cls}`}>
      {platform}
    </span>
  );
}
