#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <structmember.h>
#include <string.h>

/* Every item is in one circular FIFO. A full write moves the victim's
   link to the writer's tail, transferring its old reference to the caller. */
typedef struct Link {
    struct Link *next;
    PyObject *item;
    int64_t timestamp;
} Link;

typedef struct Node Node;
typedef struct User User;
typedef struct {
    User *single, *second;  /* two FIFO candidates, then spill to the trie */
    User *hint;    /* exact-key shortcut to a trie leaf */
    Py_ssize_t indexed;
} Slot;

struct Node {
    Node *parent;
    User *winner;
    int bit;  /* -1 at a user; otherwise a bit in the length-prefixed ID */
};

typedef struct {
    Node node;
    User *runner;
    Node *child[2];
} Branch;

struct User {
    Node node;
    Py_ssize_t count;
    int64_t oldest;
    Link *tail;
    Slot *slot;
    uint64_t tag;
    unsigned char key[65];
    User *prev, *next;
};

typedef struct {
    PyObject_HEAD
    Node *root;
    Slot *slots;
    unsigned mask;
    User *first, *last_single, *pending;
    uint64_t capacity;
    Py_ssize_t size;
    int64_t last;
    PyObject *time_name;
    PyObject *owner_name;
    PyObject *item_type;
    Py_ssize_t time_offset, owner_offset;
} Cache;

static inline int side(const unsigned char *key, int bit) {
    return (key[bit >> 3] >> (7 - (bit & 7))) & 1;
}

typedef struct {
    const char *data;
    unsigned char length;
    uint64_t tag;
} Key;

static User *lookup(Node *node, Key key) {
    while (node->bit >= 0) {
        int byte = node->bit >> 3;
        unsigned value = byte == 0 ? key.length :
                         byte <= key.length ? (unsigned char)key.data[byte - 1] : 0;
        node = ((Branch *)node)->child[(value >> (7 - (node->bit & 7))) & 1];
    }
    return (User *)node;
}

static inline User *better(User *a, User *b) {
    if (a->count != b->count) return a->count > b->count ? a : b;
    return a->oldest < b->oldest ? a : b;
}

/* A changed head may still win here but lose further up the tree.
   Recompute the whole path, even when the winning pointer is unchanged. */
static inline User *play(Branch *b, User *left, User *right) {
    User *winner = better(left, right);
    b->runner = winner == left ? right : left;
    return b->node.winner = winner;
}

static void repair(Node *node) {
    while (node) {
        Branch *b = (Branch *)node;
        play(b, b->child[0]->winner, b->child[1]->winner);
        node = node->parent;
    }
}

/* The last writer's increase can wait one turn. If it immediately loses
   an item its count is back to the indexed count, and only the head got
   newer. Stop at the first subtree that it already lost. */
static void demote(User *user) {
    Node *node = user->node.parent;
    User *candidate = user;
    while (node && node->winner == user) {
        Branch *b = (Branch *)node;
        candidate = play(b, candidate, b->runner);
        node = node->parent;
    }
    if (node) ((Branch *)node)->runner = candidate;
}

static void replace(Cache *cache, Node *old, Node *replacement) {
    Branch *parent = (Branch *)old->parent;
    if (parent) parent->child[parent->child[1] == old] = replacement;
    else cache->root = replacement;
    replacement->parent = (Node *)parent;
}

/* The new user is distinct from match. Insert one branch where the
   keys first differ, keeping bit positions strictly increasing. */
static void insert(Cache *cache, User *user, User *match, Branch *branch) {
    if (!match) {
        cache->root = &user->node;
        return;
    }
    int i = 0;
    while (user->key[i] == match->key[i]) ++i;
    unsigned diff = user->key[i] ^ match->key[i];
    int bit = i * 8;
    while (!(diff & 128)) {
        ++bit;
        diff <<= 1;
    }
    Node *below = &match->node;
    while (below->parent && below->parent->bit > bit) below = below->parent;
    replace(cache, below, &branch->node);
    int dir = side(user->key, bit);
    branch->node.bit = bit;
    branch->child[dir] = &user->node;
    branch->child[1 - dir] = below;
    below->parent = user->node.parent = &branch->node;
    repair(&branch->node);
}

static void remove_user(Cache *cache, User *user) {
    Slot *slot = user->slot;
    if (slot->hint == user) slot->hint = NULL;
    --slot->indexed;
    Branch *parent = (Branch *)user->node.parent;
    if (parent) {
        Node *other = parent->child[parent->child[0] == &user->node];
        replace(cache, &parent->node, other);
        repair(other->parent);
        PyMem_Free(parent);
    } else {
        cache->root = NULL;
    }
    PyMem_Free(user);
}

/* A new one-item user can wait in insertion order until its next write.
   Each direct slot holds at most two such users. Further collisions enter the trie,
   so even adversarial IDs never create an unbounded search chain. */
static void enqueue(Cache *cache, User *user) {
    Slot *slot = user->slot;
    if (slot->single) slot->second = user;
    else slot->single = user;
    user->next = NULL;
    user->prev = cache->last_single;
    if (user->prev) user->prev->next = user;
    else cache->first = user;
    cache->last_single = user;
}

static void unlink_single(Cache *cache, User *user) {
    Slot *slot = user->slot;
    if (slot->single == user) slot->single = slot->second;
    slot->second = NULL;
    if (user->prev) user->prev->next = user->next;
    else cache->first = user->next;
    if (user->next) user->next->prev = user->prev;
    else cache->last_single = user->prev;
}

/* Read the suffix directly from the UTF-8 buffer. For short keys two
   overlapping loads cover every byte, without reading past either end. */
static inline uint64_t tag_for(const char *data, Py_ssize_t length) {
    uint64_t tag = 0;
    if (length >= 8) memcpy(&tag, data + length - 8, 8);
    else if (length >= 4) {
        uint32_t first, last;
        memcpy(&first, data, 4);
        memcpy(&last, data + length - 4, 4);
        tag = ((uint64_t)first << 32) | last;
    } else memcpy(&tag, data, length);
    return tag;
}

static inline Slot *slot_for(Cache *cache, Key key) {
    uint64_t h = key.tag ^ (key.tag >> 29);
    return cache->slots + (((h * UINT64_C(11400714819323198485)) >> 32) & cache->mask);
}

static inline int matches(User *user, Key key) {
    if (user->tag != key.tag || user->key[0] != key.length) return 0;
    return key.length <= 8 || !memcmp(user->key + 1, key.data, key.length - 8);
}

static inline void copy_key(User *user, Key key) {
    user->tag = key.tag;
    user->key[0] = key.length;
    memcpy(user->key + 1, key.data, key.length);
}

static inline void append(User *user, Link *link) {
    if (user->count == 0) {
        link->next = link;
        user->oldest = link->timestamp;
    } else {
        link->next = user->tail->next;
        user->tail->next = link;
    }
    user->tail = link;
    ++user->count;
}

static PyObject *change_membership(Cache *, PyObject *, int64_t, Key,
                                   User *, Slot *);

static inline PyObject *write_item(Cache *cache, PyObject *item, int64_t ts,
                                   Key key) {
    User *victim = NULL;
    if ((uint64_t)cache->size == cache->capacity) {
        victim = cache->first;
        if (cache->root)
            victim = victim ? better(victim, cache->root->winner) : cache->root->winner;
        if (cache->pending) victim = better(victim, cache->pending);
    }
    if (cache->pending && cache->pending != victim) {
        repair(cache->pending->node.parent);
        cache->pending = NULL;
    }
    int same = victim && matches(victim, key);
    Slot *slot = same ? victim->slot : slot_for(cache, key);
    int recycle = victim && victim == cache->first && !slot->indexed && !slot->second &&
                  (!slot->single || !matches(slot->single, key));
    if (same || recycle) {
        /* Same owner: rotate the ring without unlinking either end. */
        Link *head = victim->tail->next;
        PyObject *result = head->item;
        head->item = Py_NewRef(item);
        head->timestamp = cache->last = ts;
        victim->tail = head;
        victim->oldest = head->next->timestamp;
        if (victim == cache->first) {
            unlink_single(cache, victim);
            if (recycle) {
                victim->slot = slot;
                copy_key(victim, key);
            }
            enqueue(cache, victim);
        } else {
            if (cache->pending) {
                repair(victim->node.parent);
                cache->pending = NULL;
            } else demote(victim);
        }
        return result;
    }
    /* Both queues survive, so no trie splice or allocation is necessary. */
    if (victim && victim->count > 1 && slot->hint && matches(slot->hint, key)) {
        User *writer = slot->hint;
        Link *head = victim->tail->next;
        PyObject *result = head->item;
        victim->tail->next = head->next;
        victim->oldest = head->next->timestamp;
        --victim->count;
        demote(victim);
        head->item = Py_NewRef(item);
        head->timestamp = cache->last = ts;
        append(writer, head);
        cache->pending = writer;
        return result;
    }
    return change_membership(cache, item, ts, key, victim, slot);
}

static PyObject *change_membership(Cache *cache, PyObject *item, int64_t ts,
                                   Key key, User *victim, Slot *slot) {
    User *writer = NULL, *match = NULL;
    if (slot->hint && matches(slot->hint, key))
        writer = slot->hint;
    else if (slot->single && matches(slot->single, key))
        writer = slot->single;
    else if (slot->second && matches(slot->second, key))
        writer = slot->second;
    else if (slot->indexed) {
        match = lookup(cache->root, key);
        if (matches(match, key)) writer = match;
    }
    int is_new = !writer;
    int stage = is_new && !slot->second;
    int promote = writer && (writer == slot->single || writer == slot->second);
    int add_leaf = promote || (is_new && !stage);
    Branch *branch = NULL;

    /* Reserve all memory before changing an index or taking ownership. */
    if (is_new) {
        writer = PyMem_Malloc(sizeof(User));
        if (!writer) return PyErr_NoMemory();
        writer->slot = slot;
        writer->node.parent = NULL;
        writer->node.bit = -1;
        writer->node.winner = writer;
        writer->count = 0;
        copy_key(writer, key);
    }
    if (add_leaf && cache->root) {
        if (!match) match = lookup(cache->root, key);
        branch = PyMem_Malloc(sizeof(Branch));
        if (!branch) {
            if (is_new) PyMem_Free(writer);
            return PyErr_NoMemory();
        }
    }
    Link *link;
    PyObject *result;
    if (victim) {
        link = victim->tail->next;
        result = link->item;
        victim->tail->next = link->next;
        if (--victim->count) victim->oldest = link->next->timestamp;
        cache->pending = NULL;
        if (victim->count) demote(victim);
    } else {
        link = PyMem_Malloc(sizeof(Link));
        if (!link) {
            if (is_new) PyMem_Free(writer);
            PyMem_Free(branch);
            return PyErr_NoMemory();
        }
        ++cache->size;
        result = Py_NewRef(Py_None);
    }
    link->item = Py_NewRef(item);
    link->timestamp = cache->last = ts;
    append(writer, link);

    /* Install the writer before pruning a singleton victim: match may
       itself be the leaf about to disappear. */
    if (stage) enqueue(cache, writer);
    else if (add_leaf) {
        if (promote) unlink_single(cache, writer);
        ++slot->indexed;
        slot->hint = writer;
        insert(cache, writer, match, branch);
    } else {
        slot->hint = writer;
        /* No further tree changes until the next victim selection. */
        if (victim && victim->count) cache->pending = writer;
        else repair(writer->node.parent);
    }
    if (victim) {
        if (victim == cache->first) {
            unlink_single(cache, victim);
            PyMem_Free(victim);
        } else if (!victim->count) remove_user(cache, victim);
    }
    return result;
}

static PyObject *put(Cache *cache, PyObject *item) {
    int exact = (PyObject *)Py_TYPE(item) == cache->item_type;
    PyObject *time = exact ? *(PyObject **)((char *)item + cache->time_offset) : NULL;
    int borrowed = time != NULL;
    if (!time) time = PyObject_GetAttr(item, cache->time_name);
    if (!time) return NULL;
    int64_t ts;
    int valid = PyLong_CheckExact(time);
#if defined(PyUnstable_Long_IsCompact) && defined(PyUnstable_Long_CompactValue)
    if (valid && PyUnstable_Long_IsCompact((PyLongObject *)time)) {
        ts = PyUnstable_Long_CompactValue((PyLongObject *)time);
    } else
#endif
    {
        ts = valid ? PyLong_AsLongLong(time) : -1;
        valid = valid && (ts != -1 || !PyErr_Occurred());
    }
    if (!borrowed) Py_DECREF(time);
    if (!valid) {
        PyErr_SetString(PyExc_ValueError, "timestamp must be a signed 64-bit integer");
        return NULL;
    }
    PyObject *owner = exact ? *(PyObject **)((char *)item + cache->owner_offset) : NULL;
    borrowed = owner != NULL;
    if (!owner) owner = PyObject_GetAttr(item, cache->owner_name);
    if (!owner) return NULL;
    Py_ssize_t length = 0;
    const char *bytes = NULL;
    if (PyUnicode_CheckExact(owner) && PyUnicode_IS_ASCII(owner)) {
        bytes = (const char *)PyUnicode_1BYTE_DATA(owner);
        length = PyUnicode_GET_LENGTH(owner);
    } else if (PyUnicode_Check(owner) && PyUnicode_GET_LENGTH(owner) <= 64) {
        bytes = PyUnicode_AsUTF8AndSize(owner, &length);
        if (!bytes) {
            if (!borrowed) Py_DECREF(owner);
            return NULL;
        }
    }
    if (!bytes || length > 64) {
        if (!borrowed) Py_DECREF(owner);
        PyErr_SetString(PyExc_ValueError, "user_id must be a string of at most 64 UTF-8 bytes");
        return NULL;
    }
    if (cache->size && ts <= cache->last) {
        if (!borrowed) Py_DECREF(owner);
        PyErr_SetString(PyExc_ValueError, "timestamps must be strictly increasing");
        return NULL;
    }
    Key key = {bytes, (unsigned char)length, tag_for(bytes, length)};
    PyObject *result = write_item(cache, item, ts, key);
    if (!borrowed) Py_DECREF(owner);
    return result;
}

static PyObject *put_one(Cache *cache, PyObject *const *args, Py_ssize_t n, PyObject *kw) {
    if (kw) {
        if (n != 0 || PyTuple_GET_SIZE(kw) != 1 ||
            PyUnicode_CompareWithASCIIString(PyTuple_GET_ITEM(kw, 0), "item") != 0) {
            PyErr_SetString(PyExc_TypeError, "expected one item");
            return NULL;
        }
    } else if (n != 1) {
        PyErr_SetString(PyExc_TypeError, "expected one item");
        return NULL;
    }
    return put(cache, args[0]);
}

/* Keep the same validation and mutations as single writes. A tuple pins
   every input, even when a custom property mutates the caller's list. */
static PyObject *put_many(Cache *cache, PyObject *items) {
    PyObject *batch = PySequence_Tuple(items);
    if (!batch) return NULL;
    Py_ssize_t n = PyTuple_GET_SIZE(batch);
    PyObject *out = PyList_New(n);
    if (out) {
        for (Py_ssize_t i = 0; i < n; ++i) {
            PyObject *result = put(cache, PyTuple_GET_ITEM(batch, i));
            if (!result) {
                Py_CLEAR(out);
                break;
            }
            PyList_SET_ITEM(out, i, result);
        }
    }
    Py_DECREF(batch);
    return out;
}

/* The maximum recursion depth is 65 * 8. Visit items for cycle collection
   and take a reference-counted snapshot before allocating Python lists. */
static int visit_items(Node *node, visitproc visit, void *arg) {
    if (!node) return 0;
    if (node->bit >= 0) {
        Branch *branch = (Branch *)node;
        int rc = visit_items(branch->child[0], visit, arg);
        return rc ? rc : visit_items(branch->child[1], visit, arg);
    }
    User *user = (User *)node;
    Link *link = user->tail;
    do {
        link = link->next;
        Py_VISIT(link->item);
    } while (link != user->tail);
    return 0;
}

static int visit_all(Cache *cache, visitproc visit, void *arg) {
    int rc = visit_items(cache->root, visit, arg);
    if (rc) return rc;
    for (User *u = cache->first; u; u = u->next) Py_VISIT(u->tail->item);
    return 0;
}

static int traverse(Cache *cache, visitproc visit, void *arg) {
    Py_VISIT(cache->time_name);
    Py_VISIT(cache->owner_name);
    Py_VISIT(cache->item_type);
    return visit_all(cache, visit, arg);
}

static void release(Node *node) {
    if (node->bit >= 0) {
        Branch *b = (Branch *)node;
        release(b->child[0]);
        release(b->child[1]);
    } else {
        User *user = (User *)node;
        Link *link = user->tail->next;
        user->tail->next = NULL;
        while (link) {
            Link *next = link->next;
            Py_DECREF(link->item);
            PyMem_Free(link);
            link = next;
        }
    }
    PyMem_Free(node);
}

static int clear(Cache *cache) {
    Node *root = cache->root;
    User *single = cache->first;
    cache->root = NULL;
    cache->first = cache->last_single = cache->pending = NULL;
    cache->size = 0;
    if (cache->slots) memset(cache->slots, 0, (cache->mask + 1) * sizeof(Slot));
    if (root) release(root);
    while (single) {
        User *next = single->next;
        release(&single->node);
        single = next;
    }
    return 0;
}

static void dealloc(Cache *cache) {
    PyObject_GC_UnTrack(cache);
    Py_TRASHCAN_BEGIN(cache, dealloc)
    clear(cache);
    PyMem_Free(cache->slots);
    Py_XDECREF(cache->time_name);
    Py_XDECREF(cache->owner_name);
    Py_XDECREF(cache->item_type);
    Py_TYPE(cache)->tp_free((PyObject *)cache);
    Py_TRASHCAN_END
}

static Py_ssize_t size(Cache *cache) {
    return cache->size;
}

static int collect(PyObject *item, void *arg) {
    PyObject ***cursor = arg;
    *(*cursor)++ = Py_NewRef(item);
    return 0;
}

static PyObject *snapshot(Cache *cache, PyObject *unused) {
    Py_ssize_t n = cache->size;
    PyObject **items = PyMem_Calloc(n, sizeof(PyObject *));
    if (!items) return PyErr_NoMemory();
    PyObject **cursor = items;
    visit_all(cache, collect, &cursor);
    PyObject *list = PyList_New(n);
    for (Py_ssize_t i = 0; i < n; ++i) {
        if (list) PyList_SET_ITEM(list, i, items[i]);
        else Py_DECREF(items[i]);
    }
    PyMem_Free(items);
    return list;
}

/* Resolve real CPython slot descriptors once. Only exact instances use
   these offsets. Subclasses and uninitialized fields use normal lookup. */
static Py_ssize_t offset(PyObject *type, PyObject *name) {
    PyObject *slot = PyObject_GetAttr(type, name);
    if (!slot) {
        PyErr_Clear();
        return 0;
    }
    Py_ssize_t result = 0;
    if (Py_IS_TYPE(slot, &PyMemberDescr_Type) && PyDescr_TYPE(slot) == (PyTypeObject *)type) {
        PyMemberDef *member = ((PyMemberDescrObject *)slot)->d_member;
        if (member->type == T_OBJECT_EX && member->offset >= (Py_ssize_t)sizeof(PyObject)
            && member->offset <= ((PyTypeObject *)type)->tp_basicsize - (Py_ssize_t)sizeof(void *))
            result = member->offset;
    }
    Py_DECREF(slot);
    return result;
}

static PyObject *create(PyTypeObject *type, PyObject *args, PyObject *kw) {
    static char *names[] = {"capacity", NULL};
    PyObject *value;
    if (!PyArg_ParseTupleAndKeywords(args, kw, "O:Cache", names, &value)) return NULL;
    uint64_t capacity = PyLong_CheckExact(value) ? PyLong_AsUnsignedLongLong(value) : 0;
    if (!capacity || PyErr_Occurred()) {
        PyErr_SetString(PyExc_ValueError, "capacity must be a positive 64-bit unsigned integer");
        return NULL;
    }
    Cache *cache = (Cache *)type->tp_alloc(type, 0);
    if (!cache) return NULL;
    cache->capacity = capacity;
    unsigned slots = 16;
    while (slots < 32768 && slots / 8 < capacity) slots *= 2;
    cache->mask = slots - 1;
    cache->slots = PyMem_Calloc(slots, sizeof(Slot));
    if (!cache->slots) {
        Py_DECREF(cache);
        return PyErr_NoMemory();
    }
    cache->time_name = PyUnicode_InternFromString("timestamp");
    cache->owner_name = PyUnicode_InternFromString("user_id");
    if (!cache->time_name || !cache->owner_name) {
        Py_DECREF(cache);
        return NULL;
    }
    PyObject *model = PyObject_GetAttrString((PyObject *)type, "_model");
    if (model) {
        if (PyType_Check(model)) {
            cache->time_offset = offset(model, cache->time_name);
            cache->owner_offset = offset(model, cache->owner_name);
            if (cache->time_offset && cache->owner_offset) cache->item_type = Py_NewRef(model);
        }
        Py_DECREF(model);
    } else {
        PyErr_Clear();
    }
    return (PyObject *)cache;
}

static PyMethodDef methods[] = {
    {"put", (PyCFunction)(void(*)(void))put_one, METH_FASTCALL | METH_KEYWORDS,
     "Insert one item and return the victim or None."},
    {"addItem", (PyCFunction)(void(*)(void))put_one, METH_FASTCALL | METH_KEYWORDS, "Alias of put."},
    {"put_many", (PyCFunction)put_many, METH_O, "Apply a finite batch and return victims in order."},
    {"_snapshot", (PyCFunction)snapshot, METH_NOARGS, NULL},
    {NULL}
};

static PySequenceMethods sequence;
static PyTypeObject cache_type = {PyVarObject_HEAD_INIT(NULL, 0)};
static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "_native", NULL, -1, NULL
};

PyMODINIT_FUNC PyInit__native(void) {
    sequence.sq_length = (lenfunc)size;
    cache_type.tp_name = "fair_cache._native.NativeCache";
    cache_type.tp_basicsize = sizeof(Cache);
    cache_type.tp_flags = Py_TPFLAGS_DEFAULT | Py_TPFLAGS_BASETYPE | Py_TPFLAGS_HAVE_GC;
    cache_type.tp_new = create;
    cache_type.tp_dealloc = (destructor)dealloc;
    cache_type.tp_traverse = (traverseproc)traverse;
    cache_type.tp_clear = (inquiry)clear;
    cache_type.tp_methods = methods;
    cache_type.tp_as_sequence = &sequence;
    if (PyType_Ready(&cache_type) < 0) return NULL;
    PyObject *m = PyModule_Create(&module);
    if (!m) return NULL;
    if (PyModule_AddObjectRef(m, "NativeCache", (PyObject *)&cache_type) < 0) {
        Py_DECREF(m);
        return NULL;
    }
    return m;
}
