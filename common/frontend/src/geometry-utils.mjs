// Manual zones are persisted in original-page percentages. Their display can
// change with preprocessing without changing the document area they identify.
export function inverseAffine(matrix) {
  validateAffine(matrix);
  const [[a,b,c],[d,e,f]] = matrix;
  const det = a*e-b*d;
  if (!Number.isFinite(det) || Math.abs(det) < 1e-12) throw new Error('Transformare geometrică invalidă');
  return [[e/det,-b/det,(b*f-e*c)/det],[-d/det,a/det,(d*c-a*f)/det],[0,0,1]];
}

function validateAffine(matrix) {
  if (!Array.isArray(matrix) || matrix.length !== 3
    || matrix.some(row => !Array.isArray(row) || row.length !== 3 || !row.every(Number.isFinite))
    || Math.abs(matrix[2][0]) > 1e-10 || Math.abs(matrix[2][1]) > 1e-10 || Math.abs(matrix[2][2]-1) > 1e-10) {
    throw new Error('Transformare geometrică invalidă');
  }
  const determinant = matrix[0][0]*matrix[1][1]-matrix[0][1]*matrix[1][0];
  if (Math.abs(determinant) < 1e-12) throw new Error('Transformare geometrică singulară');
}

// Pointerdown and label/type/grid edits leave the polygon unchanged. Only a
// changed rectangle replaces it with the user's newly selected rectangle.
export function updateRegionBounds(region, bounds) {
  const changed = ['x','y','w','h'].some(key => key in bounds && Number(bounds[key]) !== Number(region[key]));
  if (!changed) return false;
  if (Object.values(bounds).some(value => !Number.isFinite(value))) throw new Error('Coordonate invalide');
  Object.assign(region, bounds);
  delete region.quad;
  return true;
}

function regionCorners(region) {
  const {x,y,w,h} = region;
  return region.quad ?? [[x,y],[x+w,y],[x+w,y+h],[x,y+h]];
}

// Grid axes follow the stored selection even when the page rotates or skews.
export function tableGridSegment(region, axis, percent) {
  const [tl,tr,br,bl] = regionCorners(region);
  const t = percent/100;
  const lerp = (a,b) => a.map((value,index) => value+(b[index]-value)*t);
  return axis === 'row' ? [lerp(tl,bl),lerp(tr,br)] : [lerp(tl,tr),lerp(bl,br)];
}

export function tableGridPercentAtPoint(region, axis, point) {
  const [tl,tr,,bl] = regionCorners(region);
  const ux=tr[0]-tl[0], uy=tr[1]-tl[1], vx=bl[0]-tl[0], vy=bl[1]-tl[1];
  const det=ux*vy-uy*vx;
  if (Math.abs(det) < 1e-12) return null;
  const px=point[0]-tl[0], py=point[1]-tl[1];
  return 100*(axis === 'row' ? (ux*py-uy*px)/det : (px*vy-py*vx)/det);
}

export function mapNormalizedRegion(region, geometry, inverse=false) {
  if (!geometry?.source_to_processed) return {...region};
  const source = inverse ? geometry.processed_size : geometry.source_size;
  const target = inverse ? geometry.source_size : geometry.processed_size;
  const matrix = inverse ? inverseAffine(geometry.source_to_processed) : geometry.source_to_processed;
  validateAffine(matrix);
  if (![source,target].every(size => Array.isArray(size) && size.length === 2 && size.every(value => Number.isFinite(value) && value > 0))) {
    throw new Error('Dimensiuni geometrice invalide');
  }
  const [x,y,w,h] = ['x','y','w','h'].map(key => Number(region[key] ?? 0));
  if (![x,y,w,h].every(Number.isFinite) || w < 0 || h < 0) throw new Error('Coordonate invalide');
  const corners = region.quad ?? [[x,y],[x+w,y],[x+w,y+h],[x,y+h]];
  if (!Array.isArray(corners) || corners.length !== 4
    || corners.some(point => !Array.isArray(point) || point.length !== 2 || !point.every(Number.isFinite))) {
    throw new Error('Poligon geometric invalid');
  }
  const quad = corners.map(([px,py]) => {
    const sx = px*source[0]/100, sy = py*source[1]/100;
    return [(matrix[0][0]*sx+matrix[0][1]*sy+matrix[0][2])*100/target[0],
      (matrix[1][0]*sx+matrix[1][1]*sy+matrix[1][2])*100/target[1]];
  });
  const left = Math.max(0,Math.min(100,...quad.map(p=>p[0])));
  const top = Math.max(0,Math.min(100,...quad.map(p=>p[1])));
  const right = Math.max(0,Math.min(100,Math.max(...quad.map(p=>p[0]))));
  const bottom = Math.max(0,Math.min(100,Math.max(...quad.map(p=>p[1]))));
  return {...region,x:left,y:top,w:Math.max(0,right-left),h:Math.max(0,bottom-top),quad};
}
