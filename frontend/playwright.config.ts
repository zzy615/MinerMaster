import {defineConfig} from '@playwright/test';
export default defineConfig({
 testDir:'./e2e', workers:1, timeout:90000,
 use:{baseURL:process.env.MINERMASTER_E2E_URL||'http://127.0.0.1:8766',viewport:{width:1440,height:1000},
  launchOptions:{executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'}},
 reporter:[['list']],outputDir:'../reports/browser-artifacts'
});
