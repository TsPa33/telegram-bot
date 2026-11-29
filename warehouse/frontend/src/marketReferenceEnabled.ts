// Staging can pause automated price references without changing manual selling prices.
export const marketReferenceEnabled = (import.meta as ImportMeta & {env?: Record<string,string|undefined>}).env?.VITE_WAREHOUSE_MARKET_REFERENCE_ENABLED !== 'false';

// Read-only imported price projection can be enabled while external lookup and
// bulk seller-price operations remain disabled.
export const storedPriceReferenceEnabled = marketReferenceEnabled || (import.meta as ImportMeta & {env?: Record<string,string|undefined>}).env?.VITE_WAREHOUSE_STORED_PRICE_REFERENCE_ENABLED === 'true';
