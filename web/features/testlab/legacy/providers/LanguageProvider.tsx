"use client";

import * as React from "react";
import { Language, getTranslation } from "@/features/testlab/legacy/lib/translations";

interface LanguageContextType {
  language: Language;
  setLanguage: (language: Language) => void;
  t: (key: string, params?: Record<string, string>) => string;
}

const LanguageContext = React.createContext<LanguageContextType | undefined>(
  undefined
);

const LANGUAGE_STORAGE_KEY = "app-language";

export function LanguageProvider({ children }: { children: React.ReactNode }) {
  const [language, setLanguageState] = React.useState<Language>("zh");
  const [mounted, setMounted] = React.useState(false);

  // 初始化语言设置
  React.useEffect(() => {
    const savedLanguage = localStorage.getItem(LANGUAGE_STORAGE_KEY) as Language;
    if (savedLanguage && ["zh", "en", "ja"].includes(savedLanguage)) {
      setLanguageState(savedLanguage);
    }
    setMounted(true);
  }, []);

  const setLanguage = React.useCallback((newLanguage: Language) => {
    setLanguageState(newLanguage);
    localStorage.setItem(LANGUAGE_STORAGE_KEY, newLanguage);
    // 更新 HTML lang 属性
    if (typeof document !== "undefined") {
      const langMap = {
        zh: "zh-CN",
        en: "en",
        ja: "ja",
      };
      document.documentElement.lang = langMap[newLanguage];
    }
  }, []);

  const t = React.useCallback(
    (key: string, params?: Record<string, string>) => {
      return getTranslation(language, key, params);
    },
    [language]
  );

  const value = React.useMemo(
    () => ({
      language,
      setLanguage,
      t,
    }),
    [language, setLanguage, t]
  );

  // 首帧直接按默认语言渲染，避免整棵子树在水合前是空白
  void mounted;

  return (
    <LanguageContext.Provider value={value}>
      {children}
    </LanguageContext.Provider>
  );
}

export function useLanguage() {
  const context = React.useContext(LanguageContext);
  if (context === undefined) {
    throw new Error("useLanguage must be used within a LanguageProvider");
  }
  return context;
}

