from security.permissions import HasScope


class HasNERCalculationsCreateScope(HasScope):
    required_scope = "ner:calculations:create"