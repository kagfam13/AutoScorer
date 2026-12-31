import { ApplicationConfig, provideZoneChangeDetection } from '@angular/core';
import { provideHttpClient } from '@angular/common/http';
import { provideRouter } from '@angular/router';

import { routes } from './app.routes';

// The dashboard container uses mutable fields rather than signals, so it still
// relies on zone-based change detection (zoneless is the default since v21).
export const appConfig: ApplicationConfig = {
  providers: [provideZoneChangeDetection(), provideHttpClient(), provideRouter(routes)]
};
