import { apiClient } from '@/api/client';

/** One field of a plugin's preference schema (a pydantic JSON schema, M18). */
export interface PreferenceField {
  title?: string;
  description?: string;
  type?: string;
  enum?: string[];
  anyOf?: PreferenceField[];
  minimum?: number;
  maximum?: number;
  exclusiveMinimum?: number;
  maxLength?: number;
}

export type PreferenceValues = Record<string, string | number>;

/** A plugin's saved preferences: what its requests assume when the user leaves it out. */
export interface PluginPreferences {
  plugin: string;
  schema: { properties: Record<string, PreferenceField> };
  values: PreferenceValues;
  summary: string;
}

const base = '/api/preferences';

export const preferencesApi = {
  list: async (): Promise<PluginPreferences[]> => (await apiClient.get(base)).data,

  save: async (plugin: string, values: PreferenceValues): Promise<PluginPreferences> =>
    (await apiClient.post(`${base}/${encodeURIComponent(plugin)}`, { values })).data,

  clear: async (plugin: string): Promise<PluginPreferences> =>
    (await apiClient.post(`${base}/${encodeURIComponent(plugin)}/clear`)).data,
};

/** The non-null part of an Optional field: `anyOf: [{...}, {type: 'null'}]`. */
export const fieldKind = (field: PreferenceField): PreferenceField => {
  const options = field.anyOf?.filter((f) => f.type !== 'null') ?? [];
  return options.length === 1 ? { ...field, ...options[0], anyOf: undefined } : field;
};
