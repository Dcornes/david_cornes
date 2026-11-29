import type * as Mapbox from 'mapbox-gl';
import { MAPBOX_PUBLIC_TOKEN } from './env.generated';

export { MAPBOX_PUBLIC_TOKEN };

/** Mapbox Outdoors: terrain shading, contours, forest, and ski runs and lifts drawn in. */
export const OUTDOORS_STYLE = 'mapbox://styles/mapbox/outdoors-v12';
export const MAPBOX_DEM = 'mapbox://mapbox.mapbox-terrain-dem-v1';
// Esri imagery: Mapbox Satellite tiles were refused (429) on this account when tried.
export const SATELLITE_TILES = 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}';
export const SATELLITE_ATTRIBUTION = 'Imagery &copy; Esri, Maxar, Earthstar Geographics, and the GIS User Community';
export const EMPTY: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: [] };

/** Haze towards the horizon in 3D. */
export const FOG: Mapbox.FogSpecification = {
  range: [1, 12],
  color: '#f4f7fb',
  'horizon-blend': 0.08,
  'high-color': '#b9cbe3',
  'space-color': '#dde6f2',
};

/** A light snowfall for the 3D views. */
export const SNOWFALL: Mapbox.SnowSpecification = {
  density: 0.35,
  intensity: 0.6,
  'center-thinning': 0.3,
  opacity: 0.8,
  'flake-size': 0.7,
  vignette: 0,
};

let loading: Promise<typeof Mapbox> | undefined;

/**
 * Mapbox GL JS, loaded on first use. It's the CSP build, with its worker served as a separate
 * file (copied from the package by angular.json): the regular build makes its worker from its
 * own source, which the site's minifier breaks.
 */
export function loadMapbox(): Promise<typeof Mapbox> {
  loading ??= import('mapbox-gl/dist/mapbox-gl-csp.js').then((module) => {
    const ml = ((module as unknown as { default?: typeof Mapbox }).default ?? module) as typeof Mapbox;
    (ml as unknown as { workerUrl: string }).workerUrl = '/mapbox-gl-csp-worker.js';
    return ml;
  });
  return loading;
}
