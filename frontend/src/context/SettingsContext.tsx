import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react';
import { api } from '../api/client';
import type { AppearanceSettings, AppSettings, AppSettingsUpdate } from '../api/types';
import {
  DEFAULT_APPEARANCE,
  DEFAULT_EXPERIENCE,
  applyAppearanceSettings,
  loadCachedAppearance,
  saveCachedAppearance,
} from '../lib/theme';

const DEFAULT_APP_SETTINGS: AppSettings = {
  ai: {
    model: 'gpt-4o-mini',
    base_url: 'https://api.openai.com/v1',
    fallback_enabled: true,
    fallback_models: ['gpt-4o-mini', 'gpt-4.1-mini', 'gpt-4o'],
    configured: false,
    api_key_hint: null,
    proxy_url: null,
  },
  appearance: loadCachedAppearance(),
  experience: DEFAULT_EXPERIENCE,
};

interface SettingsContextValue {
  settings: AppSettings;
  loaded: boolean;
  saving: boolean;
  refreshSettings: () => Promise<void>;
  updateSettings: (patch: AppSettingsUpdate) => Promise<AppSettings>;
  previewAppearance: (appearance: AppearanceSettings) => void;
}

const SettingsContext = createContext<SettingsContextValue | null>(null);

export function SettingsProvider({ children }: { children: ReactNode }) {
  const [settings, setSettings] = useState<AppSettings>(DEFAULT_APP_SETTINGS);
  const [loaded, setLoaded] = useState(false);
  const [saving, setSaving] = useState(false);

  const applyAndCacheAppearance = useCallback((appearance: AppearanceSettings) => {
    applyAppearanceSettings(appearance);
    saveCachedAppearance(appearance);
  }, []);

  const refreshSettings = useCallback(async () => {
    try {
      const next = await api.getSettings();
      setSettings(next);
      applyAndCacheAppearance(next.appearance);
    } catch {
      applyAppearanceSettings(DEFAULT_APPEARANCE);
    } finally {
      setLoaded(true);
    }
  }, [applyAndCacheAppearance]);

  useEffect(() => {
    void refreshSettings();
  }, [refreshSettings]);

  const previewAppearance = useCallback((appearance: AppearanceSettings) => {
    applyAppearanceSettings(appearance);
  }, []);

  const updateSettings = useCallback(
    async (patch: AppSettingsUpdate): Promise<AppSettings> => {
      setSaving(true);
      try {
        const updated = await api.updateSettings(patch);
        setSettings(updated);
        applyAndCacheAppearance(updated.appearance);
        if (patch.experience) {
          try {
            localStorage.setItem('mv_view', updated.experience.default_view);
            localStorage.setItem('mv_page_size', String(updated.experience.default_page_size));
            localStorage.setItem(
              'mv_infinite_scroll',
              updated.experience.infinite_scroll ? '1' : '0',
            );
          } catch {
            // ignore storage errors
          }
        }
        return updated;
      } finally {
        setSaving(false);
      }
    },
    [applyAndCacheAppearance],
  );

  return (
    <SettingsContext.Provider
      value={{
        settings,
        loaded,
        saving,
        refreshSettings,
        updateSettings,
        previewAppearance,
      }}
    >
      {children}
    </SettingsContext.Provider>
  );
}

export function useSettings(): SettingsContextValue {
  const ctx = useContext(SettingsContext);
  if (!ctx) {
    throw new Error('useSettings must be used inside SettingsProvider');
  }
  return ctx;
}
