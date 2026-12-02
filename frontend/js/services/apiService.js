import authService from './authService.js';

async function baseRequest(path, options = {}) {
  const headers = new Headers(options.headers || {});
  const token = authService.getToken();
  if (token && !headers.has('Authorization')) headers.set('Authorization', `Bearer ${token}`);
  const response = await fetch(path, { ...options, headers });
  if (response.status === 401) {
    try { await authService.logout(); } catch {}
  }
  if (!response.ok) {
    let data = null;
    try { data = await response.clone().json(); } catch {}
    let message = data?.message || data?.error;
    if (!message) {
      try { message = await response.clone().text(); } catch {}
    }
    const err = new Error(message || `Request failed: ${response.status}`);
    if (data?.code) err.code = data.code;
    if (data?.valid_statuses) err.validStatuses = data.valid_statuses;
    throw err;
  }
  return response;
}

const reqJson = (path, opts) => baseRequest(path, opts).then((r) => r.json());
const sendJson = (path, method, body) =>
  reqJson(path, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

export const request = (path, options = {}) => baseRequest(path, options);
export const getWarranties = (q = '') => reqJson(`/api/warranties${q ? `?${q}` : ''}`);
export const createWarranty = (formData) => reqJson('/api/warranties', { method: 'POST', body: formData });
export const updateWarranty = (id, formData) => reqJson(`/api/warranties/${id}`, { method: 'PUT', body: formData });
export const deleteWarranty = (id) => baseRequest(`/api/warranties/${id}`, { method: 'DELETE' }).then(() => true);
export const getStatistics = () => reqJson('/api/statistics');
export function listWarranties({ scope = 'personal', archived = false, includeArchived = false, signal } = {}) {
  const base = scope === 'global' ? '/api/warranties/global' : '/api/warranties';
  const path = archived ? `${base}/archived` : (includeArchived ? `${base}?include_archived=true` : base);
  return reqJson(path, signal ? { signal } : {});
}
export const getGlobalViewStatus = () => reqJson('/api/settings/global-view-status');
export const getUserPreferences = () => reqJson('/api/auth/preferences');
export const saveUserPreferences = (prefs) => sendJson('/api/auth/preferences', 'PUT', prefs);
export const savePreferences = (prefs) => sendJson('/api/auth/preferences', 'POST', prefs);
export const getUser = () => reqJson('/api/auth/user');
export const getSiteSettings = () => reqJson('/api/admin/settings');
export const saveSiteSettings = (settings) => sendJson('/api/admin/settings', 'PUT', settings);
export const getUsers = () => reqJson('/api/admin/users');
export const updateUser = (userId, data) => sendJson(`/api/admin/users/${userId}`, 'PUT', data);
export const deleteUser = (userId) => baseRequest(`/api/admin/users/${userId}`, { method: 'DELETE' }).then(() => true);
export const getAuditTrail = () => reqJson('/api/admin/audit-trail');
export const triggerNotifications = () => reqJson('/api/admin/send-notifications', { method: 'POST' });
export const getTags = (force = false) => reqJson(force ? '/api/tags?force=1' : '/api/tags');
export const createTagRequest = (payload) => sendJson('/api/tags', 'POST', payload);
export const updateTagRequest = (id, payload) => sendJson(`/api/tags/${id}`, 'PUT', payload);
export const deleteTagRequest = (id) => baseRequest(`/api/tags/${id}`, { method: 'DELETE' }).then(() => true);

if (typeof window !== 'undefined') {
  const originalFetch = window.fetch.bind(window);
  window.fetch = async (input, init = {}) => {
    try {
      const url = typeof input === 'string' ? input : input?.url || '';
      if (url.startsWith('/api')) {
        const headers = new Headers(init?.headers || {});
        if (!headers.has('Authorization')) {
          const token = authService.getToken();
          if (token) headers.set('Authorization', `Bearer ${token}`);
        }
        return originalFetch(input, { ...init, headers });
      }
    } catch {}
    return originalFetch(input, init);
  };
  window.api = {
    getWarranties, updateWarranty, deleteWarranty, getStatistics, request, savePreferences,
    getUser, getSiteSettings, saveSiteSettings, getUsers, updateUser, deleteUser, getAuditTrail, triggerNotifications,
  };
}

export default {
  getWarranties, createWarranty, updateWarranty, deleteWarranty, getStatistics, listWarranties,
  getGlobalViewStatus, getUserPreferences, saveUserPreferences, request, savePreferences,
  getUser, getSiteSettings, saveSiteSettings, getUsers, updateUser, deleteUser, getAuditTrail,
  triggerNotifications, getTags, createTagRequest, updateTagRequest, deleteTagRequest,
};
