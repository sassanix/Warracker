// Shared Edit, Delete, Tag Management, and Paperless Browser modals
// injected once per page so index.html and status.html stay in sync.

const WARRANTY_TYPE_OPTIONS = [
  ['', 'warranties.select_warranty_type', 'Select warranty type...'],
  ['Standard', 'warranties.standard', 'Standard'],
  ['Extended', 'warranties.extended', 'Extended'],
  ['Manufacturer', 'warranties.manufacturer', 'Manufacturer'],
  ['Third Party', 'warranties.third_party', 'Third Party'],
  ['Store', 'warranties.store', 'Store'],
  ['Premium', 'warranties.premium', 'Premium'],
  ['Limited', 'warranties.limited', 'Limited'],
  ['Full', 'warranties.full', 'Full'],
  ['Parts Only', 'warranties.parts_only', 'Parts Only'],
  ['Labor Only', 'warranties.labor_only', 'Labor Only'],
  ['International', 'warranties.international', 'International'],
  ['Accidental Damage', 'warranties.accidental_damage', 'Accidental Damage'],
  ['other', 'warranties.other_custom', 'Other (Custom)'],
];

function storageSelectionHtml(id, radioName) {
  return `
    <div id="${id}" class="storage-selection" style="display: none;">
      <div class="storage-options">
        <label class="storage-option">
          <input type="radio" name="${radioName}" value="local" checked>
          <span class="storage-label"><i class="fas fa-hdd"></i> <span data-i18n="warranties.store_locally">Store Locally</span></span>
        </label>
        <label class="storage-option">
          <input type="radio" name="${radioName}" value="paperless">
          <span class="storage-label"><i class="fas fa-cloud"></i> <span data-i18n="warranties.store_in_paperless">Store in Paperless-ngx</span></span>
        </label>
      </div>
    </div>`;
}

function paperlessBrowseHtml(id, docType, selectedId) {
  return `
    <div id="${id}" class="paperless-browse-section" style="display: none;">
      <button type="button" class="btn btn-secondary btn-sm" onclick="openPaperlessBrowser('${docType}')">
        <i class="fas fa-search"></i> <span data-i18n="warranties.browse_paperless">Browse Paperless-ngx Documents</span>
      </button>
      <div id="${selectedId}" class="selected-paperless-doc" style="display: none;">
        <span class="selected-doc-name"></span>
        <button type="button" class="btn btn-danger btn-xs" onclick="clearPaperlessSelection('${docType}')">
          <i class="fas fa-times"></i>
        </button>
      </div>
    </div>`;
}

function docUploadGroupHtml(cfg) {
  return `
    <div class="form-group">
      <label data-i18n="${cfg.labelKey}">${cfg.labelText}</label>
      ${cfg.storageId ? storageSelectionHtml(cfg.storageId, cfg.storageName) : ''}
      <div class="file-input-wrapper">
        <label for="${cfg.inputId}" class="file-input-label">
          <i class="fas fa-upload"></i> <span data-i18n="warranties.choose_file">Choose File</span>
        </label>
        <input type="file" id="${cfg.inputId}" name="${cfg.inputName}" class="file-input" accept="${cfg.accept}">
      </div>
      <div id="${cfg.fileNameId}" class="file-name"></div>
      ${cfg.inputId === 'editInvoice' ? `
      <div style="margin-top: 8px;">
        <button type="button" id="editScanInvoiceBtn" class="btn btn-secondary btn-sm">
          <i class="fas fa-camera"></i> <span data-i18n="actions.scan_invoice">Scan invoice</span>
        </button>
        <input type="file" id="editScanInvoiceInput" class="file-input" accept=".pdf,.png,.jpg,.jpeg,.webp,.gif" style="display: none;">
      </div>` : ''}
      <div id="${cfg.currentId}" class="mt-10"></div>
      <button type="button" id="${cfg.deleteBtnId}" class="btn btn-danger btn-sm mt-2" style="display:none;">
        <i class="fas fa-trash"></i> <span data-i18n="${cfg.deleteKey}">${cfg.deleteText}</span>
      </button>
      ${cfg.browseId ? paperlessBrowseHtml(cfg.browseId, cfg.browseType, cfg.selectedId) : ''}
      <div class="form-group url-input-group">
        <label for="${cfg.urlId}" data-i18n="${cfg.urlKey}">${cfg.urlLabel}</label>
        <div class="input-with-icon">
          <i class="fas fa-link"></i>
          <input type="url" id="${cfg.urlId}" name="${cfg.urlName}" class="form-control" placeholder="${cfg.urlPlaceholder}">
        </div>
      </div>
    </div>`;
}

const EDIT_DOC_GROUPS = [
  {
    labelKey: 'warranties.invoice_receipt_short', labelText: 'Invoice',
    storageId: 'editInvoiceStorageSelection', storageName: 'editInvoiceStorage',
    inputId: 'editInvoice', inputName: 'invoice', accept: '.pdf,.png,.jpg,.jpeg',
    fileNameId: 'editFileName', currentId: 'currentInvoice',
    deleteBtnId: 'deleteInvoiceBtn', deleteKey: 'warranties.delete_invoice', deleteText: 'Delete Invoice',
    browseId: 'editInvoicePaperlessBrowse', browseType: 'edit_invoice', selectedId: 'selectedEditInvoiceFromPaperless',
    urlId: 'editInvoiceUrl', urlName: 'invoice_url', urlKey: 'warranties.or_link_to_invoice_url',
    urlLabel: 'Or Link to Invoice URL', urlPlaceholder: 'https://example.com/invoice.pdf',
  },
  {
    labelKey: 'warranties.product_manual_optional', labelText: 'Product Manual (Optional)',
    storageId: 'editManualStorageSelection', storageName: 'editManualStorage',
    inputId: 'editManual', inputName: 'manual', accept: '.pdf,.png,.jpg,.jpeg',
    fileNameId: 'editManualFileName', currentId: 'currentManual',
    deleteBtnId: 'deleteManualBtn', deleteKey: 'warranties.delete_manual', deleteText: 'Delete Manual',
    browseId: 'editManualPaperlessBrowse', browseType: 'edit_manual', selectedId: 'selectedEditManualFromPaperless',
    urlId: 'editManualUrl', urlName: 'manual_url', urlKey: 'warranties.or_link_to_manual_url',
    urlLabel: 'Or Link to Manual URL', urlPlaceholder: 'https://example.com/manual.pdf',
  },
  {
    labelKey: 'warranties.files_optional', labelText: 'Files (Optional)',
    inputId: 'editOtherDocument', inputName: 'other_document', accept: '.pdf,.png,.jpg,.jpeg,.webp,.gif,.zip,.rar',
    fileNameId: 'editOtherDocumentFileName', currentId: 'currentOtherDocument',
    deleteBtnId: 'deleteOtherDocumentBtn', deleteKey: 'warranties.delete_files', deleteText: 'Delete Files',
    urlId: 'editOtherDocumentUrl', urlName: 'other_document_url', urlKey: 'warranties.or_link_to_files_url',
    urlLabel: 'Or Link to Files URL', urlPlaceholder: 'https://example.com/files.zip',
  },
];

function buildEditModalHtml() {
  const typeOptions = WARRANTY_TYPE_OPTIONS
    .map(([val, key, text]) => `<option value="${val}" data-i18n="${key}">${text}</option>`)
    .join('');
  const docGroups = EDIT_DOC_GROUPS.map(docUploadGroupHtml).join('');
  return `
    <div id="editModal" class="modal-backdrop">
      <div class="modal">
        <div class="modal-header">
          <h3 class="modal-title" data-i18n="warranties.edit_warranty">Edit Warranty</h3>
          <button class="close-btn" data-dismiss="modal">&times;</button>
        </div>
        <div class="modal-body">
          <div class="edit-tabs-nav">
            <button type="button" class="edit-tab-btn active" data-tab="edit-product-info"><i class="fas fa-box"></i> <span data-i18n="warranties.product">Product</span></button>
            <button type="button" class="edit-tab-btn" data-tab="edit-warranty-details"><i class="fas fa-shield-alt"></i> <span data-i18n="warranties.warranty">Warranty</span></button>
            <button type="button" class="edit-tab-btn" data-tab="edit-documents"><i class="fas fa-file-alt"></i> <span data-i18n="warranties.documents">Documents</span></button>
            <button type="button" class="edit-tab-btn" data-tab="edit-tags"><i class="fas fa-tags"></i> <span data-i18n="warranties.tags">Tags</span></button>
          </div>
          <form id="editWarrantyForm" novalidate>
            <input type="hidden" id="editWarrantyId">
            <div class="edit-tab-content active" id="edit-product-info">
              <div class="form-group">
                <label for="editProductName" data-i18n="warranties.product_name">Product Name</label>
                <input type="text" id="editProductName" name="product_name" class="form-control" required>
              </div>
              <div class="form-group">
                <label for="editProductUrl" data-i18n="warranties.product_url_optional">Product URL (Optional)</label>
                <input type="text" id="editProductUrl" name="product_url" class="form-control" data-i18n-placeholder="warranties.product_url_placeholder" placeholder="https://example.com/product">
              </div>
              <div class="form-group">
                <label data-i18n="warranties.serial_numbers">Serial Numbers</label>
                <div id="editSerialNumbersContainer"></div>
              </div>
              <div class="form-group">
                <label for="editModelNumber" data-i18n="warranties.model_number_optional">Model Number (Optional)</label>
                <input type="text" id="editModelNumber" name="model_number" class="form-control" data-i18n-placeholder="warranties.model_number_placeholder" placeholder="e.g. SM-G991U1">
              </div>
              <div class="form-group">
                <label for="editVendor" data-i18n="warranties.vendor_optional">Vendor (Optional)</label>
                <input type="text" id="editVendor" name="vendor" class="form-control" data-i18n-placeholder="warranties.vendor_placeholder" placeholder="e.g. Amazon, Best Buy, etc.">
              </div>
            </div>
            <div class="edit-tab-content" id="edit-warranty-details">
              <div class="form-group">
                <label for="editPurchaseDate" data-i18n="warranties.purchase_date">Purchase Date</label>
                <input type="date" id="editPurchaseDate" name="purchase_date" class="form-control" required>
              </div>
              <div class="form-group">
                <label class="lifetime-label">
                  <input type="checkbox" id="editIsLifetime" name="is_lifetime" value="true">
                  <span data-i18n="warranties.lifetime_warranty">Lifetime Warranty</span>
                </label>
              </div>
              <div class="form-group" id="editWarrantyEntryMethod">
                <label data-i18n="warranties.warranty_entry_method">Warranty Entry Method</label>
                <div class="warranty-method-options">
                  <label class="radio-option">
                    <input type="radio" id="editDurationMethod" name="edit_warranty_method" value="duration" checked>
                    <span data-i18n="warranties.warranty_duration_option">Warranty Duration</span>
                  </label>
                  <label class="radio-option">
                    <input type="radio" id="editExactDateMethod" name="edit_warranty_method" value="exact_date">
                    <span data-i18n="warranties.exact_expiration_option">Exact Expiration Date</span>
                  </label>
                </div>
              </div>
              <div id="editWarrantyDurationFields">
                <div class="form-group">
                  <label for="editWarrantyDurationYears" data-i18n="warranties.warranty_period">Warranty Period</label>
                  <div class="duration-inputs">
                    <div>
                      <input type="number" id="editWarrantyDurationYears" name="warranty_duration_years" class="form-control" min="0" max="999" data-i18n-placeholder="warranties.years_placeholder" placeholder="Years">
                      <small data-i18n="warranties.years">Years</small>
                    </div>
                    <div>
                      <input type="number" id="editWarrantyDurationMonths" name="warranty_duration_months" class="form-control" min="0" max="999" data-i18n-placeholder="warranties.months_placeholder" placeholder="Months">
                      <small data-i18n="warranties.months">Months</small>
                    </div>
                    <div>
                      <input type="number" id="editWarrantyDurationDays" name="warranty_duration_days" class="form-control" min="0" max="9999" data-i18n-placeholder="warranties.days_placeholder" placeholder="Days">
                      <small data-i18n="warranties.days">Days</small>
                    </div>
                  </div>
                </div>
              </div>
              <div id="editExactExpirationField" style="display: none;">
                <div class="form-group">
                  <label for="editExactExpirationDate" data-i18n="warranties.expiration_date_label">Expiration Date</label>
                  <input type="date" id="editExactExpirationDate" name="exact_expiration_date" class="form-control">
                </div>
              </div>
              <div class="form-group expiry-reason-group" id="editExpiryChangeReasonGroup" style="display: none;">
                <label for="editExpiryChangeReason" data-i18n="warranties.expiry_change_reason_label">Reason for Expiry Change (Optional)</label>
                <input type="text" id="editExpiryChangeReason" name="expiry_change_reason" class="form-control" maxlength="255" data-i18n-placeholder="warranties.expiry_change_reason_placeholder" placeholder="e.g. Extended after repair claim, manufacturer goodwill...">
              </div>
              <div class="form-group expiry-history-section" id="editExpiryHistorySection" style="display: none;">
                <details class="expiry-history-details" id="editExpiryHistoryDetails">
                  <summary id="editExpiryHistorySummary" data-i18n="warranties.expiry_history_title">Expiry History</summary>
                  <div id="editExpiryHistoryContent" class="expiry-history-content"></div>
                </details>
              </div>
              <div class="form-group">
                <label for="editWarrantyType" data-i18n="warranties.warranty_type_optional">Warranty Type (Optional)</label>
                <select id="editWarrantyType" name="warranty_type" class="form-control">${typeOptions}</select>
                <input type="text" id="editWarrantyTypeCustom" name="warranty_type_custom" class="form-control" style="display: none; margin-top: 8px;" data-i18n-placeholder="warranties.enter_custom_warranty_type" placeholder="Enter custom warranty type">
              </div>
              <div class="form-group">
                <label for="editCurrency" data-i18n="warranties.currency">Currency</label>
                <select id="editCurrency" name="currency" class="form-control"><option value="USD">USD - US Dollar ($)</option></select>
              </div>
              <div class="form-group">
                <label for="editPurchasePrice" class="label-with-help">
                  <span data-i18n="warranties.purchase_price_optional">Purchase Price (Optional)</span>
                  <i class="fas fa-info-circle field-help-icon" data-i18n-title="warranties.purchase_price_tooltip" title="The price you paid for the product itself, not the cost of the warranty."></i>
                </label>
                <div class="price-input-wrapper" id="editPriceInputWrapper">
                  <span class="currency-symbol" id="editCurrencySymbol">$</span>
                  <input type="number" id="editPurchasePrice" name="purchase_price" class="form-control" min="0" step="0.01" placeholder="0.00">
                </div>
              </div>
              <div class="form-group">
                <label for="editNotes" data-i18n="warranties.notes_optional">Notes (Optional)</label>
                <textarea id="editNotes" name="notes" class="form-control" rows="3" data-i18n-placeholder="warranties.add_any_notes_placeholder" placeholder="Add any notes about this warranty..."></textarea>
              </div>
            </div>
            <div class="edit-tab-content" id="edit-documents">
              <div class="form-group">
                <label data-i18n="warranties.product_photo_optional">Product Photo (Optional)</label>
                <div class="file-input-wrapper">
                  <label for="editProductPhoto" class="file-input-label"><i class="fas fa-upload"></i> <span data-i18n="warranties.choose_photo">Choose Photo</span></label>
                  <input type="file" id="editProductPhoto" name="product_photo" class="file-input" accept=".png,.jpg,.jpeg,.webp">
                </div>
                <label for="editProductPhotoCamera" class="file-input-label" tabindex="0"><i class="fas fa-camera"></i> <span data-i18n="warranties.take_photo">Take Photo</span></label>
                <input type="file" accept="image/*" capture="environment" id="editProductPhotoCamera" style="display: none;">
                <div id="editProductPhotoFileName" class="file-name"></div>
                <div id="editProductPhotoPreview" class="photo-preview" style="display: none;">
                  <img id="editProductPhotoImg" src="" alt="Product Photo Preview" style="max-width: 200px; max-height: 200px; border-radius: 8px; margin-top: 10px;">
                </div>
                <input type="url" id="editProductPhotoUrl" name="product_photo_url" class="form-control photo-url-input" data-i18n-placeholder="warranties.photo_url_placeholder" placeholder="Or paste a photo URL">
                <div id="currentProductPhoto" class="mt-10"></div>
                <button type="button" id="deleteProductPhotoBtn" class="btn btn-danger btn-sm mt-2" style="display:none;">
                  <i class="fas fa-trash"></i> <span data-i18n="warranties.delete_photo">Delete Photo</span>
                </button>
              </div>
              ${docGroups}
            </div>
            <div class="edit-tab-content" id="edit-tags">
              <div class="form-group">
                <label data-i18n="warranties.add_tags">Add Tags</label>
                <p class="text-muted" data-i18n="warranties.add_tags_desc">Tags help you organize and filter your warranties</p>
                <div class="tags-container">
                  <div class="selected-tags" id="editSelectedTags"></div>
                  <div class="tags-dropdown">
                    <input type="text" id="editTagSearch" class="form-control" data-i18n-placeholder="warranties.search_or_add_new_tag" placeholder="Search or add new tag...">
                    <div class="tags-list" id="editTagsList"></div>
                  </div>
                  <div class="mt-10">
                    <button type="button" id="editManageTagsBtn" class="btn btn-secondary btn-sm">
                      <i class="fas fa-cog"></i> <span data-i18n="actions.manage_tags">Manage Tags</span>
                    </button>
                  </div>
                </div>
              </div>
            </div>
          </form>
        </div>
        <div class="modal-footer">
          <button class="btn btn-danger" data-dismiss="modal" data-i18n="actions.cancel">Cancel</button>
          <button id="saveWarrantyBtn" class="btn btn-primary" data-i18n="warranties.save_changes">Save Changes</button>
        </div>
      </div>
    </div>`;
}

const SHARED_MODAL_BUILDERS = {
  editModal: buildEditModalHtml,
  deleteModal: () => `
    <div id="deleteModal" class="modal-backdrop">
      <div class="modal">
        <div class="modal-header">
          <h3 class="modal-title" data-i18n="warranties.confirm_delete">Confirm Delete</h3>
          <button class="close-btn" data-dismiss="modal">&times;</button>
        </div>
        <div class="modal-body">
          <p data-i18n="warranties.confirm_delete_message">Are you sure you want to delete this warranty? This action cannot be undone.</p>
          <p><strong><span data-i18n="warranties.product">Product</span>:</strong> <span id="deleteProductName"></span></p>
        </div>
        <div class="modal-footer">
          <button class="btn btn-secondary" data-dismiss="modal" data-i18n="actions.cancel">Cancel</button>
          <button id="confirmDeleteBtn" class="btn btn-danger" data-i18n="actions.delete">Delete</button>
        </div>
      </div>
    </div>`,
  tagManagementModal: () => `
    <div id="tagManagementModal" class="modal-backdrop">
      <div class="modal">
        <div class="modal-header">
          <h3 class="modal-title" data-i18n="actions.manage_tags">Manage Tags</h3>
          <button class="close-btn" data-dismiss="modal">&times;</button>
        </div>
        <div class="modal-body">
          <form id="newTagForm" class="tag-form">
            <input type="text" id="newTagName" class="form-control" data-i18n-placeholder="warranties.new_tag_name" placeholder="New tag name" required>
            <input type="color" id="newTagColor" value="#808080">
            <button type="submit" class="btn btn-primary" data-i18n="warranties.add_tag">Add Tag</button>
          </form>
          <h4 class="mt-20" data-i18n="warranties.existing_tags">Existing Tags</h4>
          <div id="existingTags" class="existing-tags"></div>
        </div>
        <div class="modal-footer">
          <button class="btn btn-secondary" data-dismiss="modal" data-i18n="actions.close">Close</button>
        </div>
      </div>
    </div>`,
  paperlessBrowserModal: () => `
    <div id="paperlessBrowserModal" class="modal-backdrop">
      <div class="modal modal-large">
        <div class="modal-header">
          <h3 class="modal-title" data-i18n="warranties.browse_paperless">Browse Paperless-ngx Documents</h3>
          <button class="close-btn" data-dismiss="modal">&times;</button>
        </div>
        <div class="modal-body">
          <div class="paperless-browser-controls">
            <div class="search-section">
              <input type="text" id="paperlessSearchInput" class="form-control" data-i18n-placeholder="paperless.search_placeholder" placeholder="Search documents by title, content, or tags...">
              <button type="button" class="btn btn-primary" id="paperlessSearchBtn"><i class="fas fa-search"></i> <span data-i18n="actions.search">Search</span></button>
              <button type="button" class="btn btn-secondary" id="paperlessShowAllBtn"><i class="fas fa-list"></i> <span data-i18n="actions.show_all">Show All</span></button>
            </div>
            <div class="filter-section">
              <select id="paperlessTypeFilter" class="form-control">
                <option value="" data-i18n="paperless.all_document_types">All Document Types</option>
                <option value="application/pdf" data-i18n="paperless.pdf_documents">PDF Documents</option>
                <option value="image/jpeg,image/jpg,image/png" data-i18n="paperless.images">Images</option>
                <option value="application/zip" data-i18n="paperless.archives">Archives</option>
              </select>
              <select id="paperlessTagFilter" class="form-control"><option value="" data-i18n="paperless.all_tags">All Tags</option></select>
            </div>
          </div>
          <div id="paperlessDocumentsList" class="paperless-documents-list">
            <div class="loading-message" style="text-align: center; padding: 20px;">
              <i class="fas fa-spinner fa-spin"></i> <span data-i18n="paperless.loading_documents">Loading documents...</span>
            </div>
          </div>
          <div class="pagination-controls" id="paperlessPagination" style="display: none;">
            <button type="button" class="btn btn-secondary" id="prevPageBtn" onclick="changePage(-1)">
              <i class="fas fa-chevron-left"></i> <span data-i18n="warranties.previous_tab">Previous</span>
            </button>
            <span id="pageInfo">Page 1 of 1</span>
            <button type="button" class="btn btn-secondary" id="nextPageBtn" onclick="changePage(1)">
              <span data-i18n="warranties.next_tab">Next</span> <i class="fas fa-chevron-right"></i>
            </button>
          </div>
        </div>
        <div class="modal-footer">
          <button class="btn btn-secondary" data-dismiss="modal" data-i18n="actions.cancel">Cancel</button>
          <button id="selectPaperlessDocBtn" class="btn btn-primary" style="display: none;">
            <i class="fas fa-check"></i> <span data-i18n="paperless.select_document">Select Document</span>
          </button>
        </div>
      </div>
    </div>`,
  ocrReviewModal: () => `
    <div id="ocrReviewModal" class="modal-backdrop">
      <div class="modal modal-large">
        <div class="modal-header">
          <h3 class="modal-title" data-i18n="messages.ocr_review_title">Review scanned invoice</h3>
          <button class="close-btn" data-dismiss="modal">&times;</button>
        </div>
        <div class="modal-body">
          <div id="ocrReviewFields"></div>
          <div id="ocrLineItemsSection" style="margin-top: 16px;">
            <h4 data-i18n="messages.ocr_pick_item">Pick the item being warrantied</h4>
            <div id="ocrLineItems"></div>
          </div>
          <p id="ocrReviewWarnings" style="margin-top: 12px; color: var(--warning-color, #856404);"></p>
          <details style="margin-top: 12px;">
            <summary data-i18n="messages.ocr_raw_text">Raw scanned text</summary>
            <pre id="ocrRawText" style="white-space: pre-wrap; max-height: 240px; overflow: auto;"></pre>
          </details>
        </div>
        <div class="modal-footer">
          <button class="btn btn-secondary" data-dismiss="modal" data-i18n="actions.cancel">Cancel</button>
          <button id="ocrUseValuesBtn" class="btn btn-primary" data-i18n="actions.use_scanned_values">Use these values</button>
        </div>
      </div>
    </div>`,
};

export function ensureSharedModals() {
  if (typeof document === 'undefined' || !document.body || typeof document.body.insertAdjacentHTML !== 'function') return;
  let injected = false;
  for (const [id, build] of Object.entries(SHARED_MODAL_BUILDERS)) {
    if (!document.getElementById(id)) {
      document.body.insertAdjacentHTML('beforeend', build());
      injected = true;
    }
  }
  if (!injected || typeof window === 'undefined' || typeof window.i18n?.t !== 'function') return;
  for (const id of Object.keys(SHARED_MODAL_BUILDERS)) {
    const root = document.getElementById(id);
    if (!root) continue;
    root.querySelectorAll('[data-i18n]').forEach((el) => {
      const k = el.getAttribute('data-i18n'), v = window.i18n.t(k);
      if (v && v !== k) el.textContent = v;
    });
    root.querySelectorAll('[data-i18n-placeholder]').forEach((el) => {
      const k = el.getAttribute('data-i18n-placeholder'), v = window.i18n.t(k);
      if (v && v !== k) el.placeholder = v;
    });
    root.querySelectorAll('[data-i18n-title]').forEach((el) => {
      const k = el.getAttribute('data-i18n-title'), v = window.i18n.t(k);
      if (v && v !== k) el.title = v;
    });
  }
}
