export interface DiffReview {
  available?: boolean;
  path?: string;
  relative_path?: string;
  operation?: "create" | "update" | "edit" | string;
  diff?: string;
  old_size?: number;
  new_size?: number;
  created?: boolean;
  has_changes?: boolean;
  error?: string;
  reason?: string;
}
