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

// --- A winter palette for the Outdoors style: snowy white-blue ground, dark blue-green forest,
// cool shading and contours. Only the base map's own layers change, so the satellite view (which
// covers them) and the ski run colours (green, blue, black) stay as they are.
const FOREST = 'hsla(170, 22%, 40%, 0.55)';
const SCRUB = 'hsla(180, 15%, 62%, 0.35)';
const OPEN = 'hsla(210, 25%, 92%, 0.5)'; // grass and fields under snow
const SNOW_GROUND = 'hsl(210, 30%, 97%)';
const WINTER_PAINT: [layer: string, property: string, value: unknown][] = [
  ['land', 'background-color', SNOW_GROUND],
  ['land-structure-polygon', 'fill-color', SNOW_GROUND],
  ['land-structure-line', 'line-color', SNOW_GROUND],
  ['road-pedestrian-polygon-fill', 'fill-color', SNOW_GROUND],
  [
    'landcover',
    'fill-color',
    ['match', ['get', 'class'], 'wood', FOREST, 'scrub', SCRUB, ['crop', 'grass'], OPEN, 'snow', '#ffffff', 'hsla(190, 15%, 70%, 0.4)'],
  ],
  [
    'landuse',
    'fill-color',
    [
      'match',
      ['get', 'class'],
      'wood', FOREST,
      'scrub', SCRUB,
      ['agriculture', 'grass'], OPEN,
      'park', 'hsl(185, 18%, 82%)',
      'glacier', '#ffffff',
      'pitch', 'hsl(200, 20%, 86%)',
      'rock', 'hsla(215, 10%, 78%, 0.6)',
      'sand', 'hsl(40, 15%, 88%)',
      'residential', 'hsl(215, 15%, 91%)',
      'hsl(215, 15%, 87%)',
    ],
  ],
  ['national-park', 'fill-color', 'hsl(185, 20%, 82%)'],
  ['national-park_tint-band', 'line-color', 'hsl(185, 20%, 78%)'],
  ['wetland', 'fill-color', 'hsl(195, 25%, 84%)'],
  ['wetland-pattern', 'fill-color', 'hsl(195, 25%, 84%)'],
  ['water', 'fill-color', 'hsl(205, 50%, 74%)'],
  ['waterway', 'line-color', 'hsl(205, 50%, 74%)'],
  [
    'hillshade',
    'fill-color',
    [
      'interpolate', ['linear'], ['zoom'],
      14, ['match', ['get', 'class'], 'shadow', 'hsla(220, 40%, 30%, 0.12)', 'hsla(0, 0%, 100%, 0.3)'],
      16, ['match', ['get', 'class'], 'shadow', 'hsla(220, 40%, 30%, 0)', 'hsla(0, 0%, 100%, 0)'],
    ],
  ],
  ['contour-line', 'line-color', 'hsl(215, 22%, 45%)'],
  ['building', 'fill-color', 'hsl(215, 12%, 80%)'],
  ['building', 'fill-outline-color', 'hsl(215, 12%, 70%)'],
];

/** Recolour the Outdoors base map for winter (layers it doesn't have are skipped). */
export function applyWinterPalette(map: Mapbox.Map): void {
  for (const [layer, property, value] of WINTER_PAINT) {
    if (map.getLayer(layer)) {
      map.setPaintProperty(layer, property as never, value as never);
    }
  }
}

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
