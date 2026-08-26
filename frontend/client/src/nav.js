export const NAV_SECTIONS = [
  {
    title: 'WORKSPACE',
    items: [
      { to: '/', key: 'overview', icon: 'grid', label: 'Overview' },
      { to: '/alerts', key: 'alerts', icon: 'bell', label: 'NSQ Alerts', count: 'open' },
      { to: '/matched', key: 'matched', icon: 'target', label: 'Matched Batches', count: 'matched' },
      { to: '/inventory', key: 'inventory', icon: 'scan', label: 'My Inventory', count: 'inventory' },
      { to: '/import', key: 'import', icon: 'upload', label: 'Import Stock' },
    ],
  },
  {
    title: 'INTELLIGENCE',
    items: [
      { to: '/reports', key: 'reports', icon: 'chart', label: 'Reports' },
      { to: '/accuracy', key: 'accuracy', icon: 'target', label: 'Screening Accuracy' },
      { to: '/lookup', key: 'lookup', icon: 'search', label: 'Batch Lookup' },
    ],
  },
  {
    title: 'EVIDENCE',
    items: [
      { to: '/ledger', key: 'ledger', icon: 'book', label: 'Compliance Ledger', count: 'ledger' },
      { to: '/how', key: 'how', icon: 'info', label: 'How It Works' },
    ],
  },
];

export const PAGE_TITLES = {
  '/': ['OVERVIEW', 'Overview'],
  '/alerts': ['NSQ ALERTS', 'NSQ alerts'],
  '/matched': ['MATCHED BATCHES', 'Matched batches'],
  '/inventory': ['MY INVENTORY', 'My inventory'],
  '/import': ['IMPORT STOCK', 'Import stock'],
  '/reports': ['REPORTS', 'Reports'],
  '/accuracy': ['SCREENING ACCURACY', 'Screening accuracy'],
  '/lookup': ['BATCH LOOKUP', 'Batch lookup'],
  '/ledger': ['COMPLIANCE LEDGER', 'Compliance ledger'],
  '/how': ['HOW IT WORKS', 'How it works'],
  '/settings': ['SETTINGS', 'Settings'],
};

export const SEARCHABLE_PATHS = new Set(['/alerts', '/matched', '/inventory', '/lookup']);
